"""True-polygon 2D pad, via, drill, solder-mask, body, and cutout checker.

Implements the deterministic ``eprjphys ci pads`` rule set using Shapely
polygons and ``STRtree`` spatial indexing:

- ``SAME_NET_OVERLAP`` (error): different components with overlapping same-net pads
- ``SAME_NET_GAP`` (warning): different components with same-net pad gap < 0.10 mm
- ``SHORT`` (error < 0.15 mm or overlap; warning < 0.20 mm): diff-net pad clearance
- ``PAD_VIA`` (error < 0.15 mm): diff-net via copper ring to pad clearance
- ``HOLE_PAD`` (error < 0.20 mm): drill hole to diff-net copper pad clearance
- ``HOLE_HOLE`` (error < 0.30 mm): hole-wall to hole-wall clearance
- ``MASK_MERGE`` (error) / ``MASK_DAM`` (warning < 0.10 mm): solder mask bridge
- ``BODY`` (error): Layer 48 component body over another component's exposed pad
  or an untented via
- ``EDGE`` / ``HOLE_EDGE`` / ``CUTOUT`` (error < 0.10 mm or outside/inside;
  warning < 0.20 mm): board outline exterior and internal cutout clearances
- ``TRACK_CLEAR`` (error < 6 mil; warning < 0.20 mm): diff-net track clearance
- ``INTRA`` (error < 3 mil; warning < 5 mil): intra-component pad clearance
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import shapely as shp
from shapely import LineString, Point, Polygon, STRtree, box
from shapely.geometry.base import BaseGeometry

from eprjphys.core.gate_findings import GateReport
from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, Pad, TraceSegment, Via
from eprjphys.core.net_classification import are_same_assigned_net
from eprjphys.core.ota_registry import get_ota_domain
from eprjphys.core.units import MIL_TO_MM

from .gate_progress import checked, gate_step
from .progressive_hooks import study_progress

DEFAULT_SOLDER_MASK_EXPANSION_MM: float = 2.0 * MIL_TO_MM  # 0.0508 mm (JLC 2 mil)
DEFAULT_VIA_MASK_EXPANSION_MM: float = -25.4 * MIL_TO_MM  # tented by default

DEFAULT_PADCHECK_RULES: dict[str, float] = {
    "same_net_gap_warn_mm": 0.10,
    "short_error_mm": 0.15,
    "short_warn_mm": 0.20,
    "pad_via_error_mm": 0.15,
    "hole_pad_error_mm": 0.20,
    "hole_hole_error_mm": 0.30,
    "mask_dam_warn_mm": 0.10,
    "edge_error_mm": 0.10,
    "edge_warn_mm": 0.20,
    "track_clear_error_mm": 6.0 * MIL_TO_MM,  # 0.1524 mm
    "track_clear_warn_mm": 0.20,
    "intra_error_mm": 3.0 * MIL_TO_MM,  # 0.0762 mm
    "intra_warn_mm": 5.0 * MIL_TO_MM,  # 0.1270 mm
}

_EPS = 1e-6
_QUAD_SEGS = 12

_TOP_TOKENS = frozenset({"top", "toplayer", "f.cu", "l1", "1"})
_BOTTOM_TOKENS = frozenset({"bottom", "bottomlayer", "b.cu", "l2", "2"})
_MULTI_TOKENS = frozenset({"multi", "multilayer", "all", "12", "through"})
# Only explicit Layer 48 / component-body graphics count as bodies. Silkscreen,
# courtyard and assembly outlines are deliberately excluded (they are larger than
# the physical body and would flag legitimate neighbouring pads).
_BODY_LAYER_TOKENS = ("48", "body", "componentshape")

BodyOutlines = Mapping[str, Sequence[Sequence[tuple[float, float]]]]


def canonical_layer(name: str) -> str:
    """Normalize common EDA copper layer aliases into canonical layer names."""
    raw = (name or "").strip()
    token = raw.lower().replace(" ", "").replace("_", "").replace("-", "")
    if token in _TOP_TOKENS:
        return "Top Layer"
    if token in _BOTTOM_TOKENS:
        return "Bottom Layer"
    if token in _MULTI_TOKENS:
        return "Multi-Layer"
    return raw


def layer_side(name: str) -> str | None:
    """Return ``'top'``, ``'bottom'``, ``'both'``, or ``None`` for an IR layer name."""
    raw = (name or "").strip().lower()
    canon = canonical_layer(name)
    if canon == "Top Layer" or "top" in raw or raw.startswith("f."):
        return "top"
    if canon == "Bottom Layer" or "bottom" in raw or raw.startswith("b."):
        return "bottom"
    if canon == "Multi-Layer":
        return "both"
    return None


def placement_faces(layer: str) -> str:
    """Use the F/B keys of assembly contours for lands and placement keepouts."""
    canonical = canonical_layer(layer)
    if canonical in ("*.Cu", "F&B.Cu", "Multi-Layer", "*"):
        return "FB"
    return {"Top Layer": "F", "Bottom Layer": "B"}.get(canonical, "")


def ordered_copper_layers(board: BoardGeometry) -> list[str]:
    """Return ordered canonical copper layer names present on the board."""
    copper = [canonical_layer(layer.name) for layer in board.copper_layers()]
    if copper:
        seen: list[str] = []
        for name in copper:
            if name not in seen:
                seen.append(name)
        return seen

    found: set[str] = set()
    for trace in board.traces:
        if trace.layer:
            found.add(canonical_layer(trace.layer))
    for poly in board.polygons:
        if poly.layer:
            found.add(canonical_layer(poly.layer))
    for pad in board.pads:
        if pad.layer:
            c = canonical_layer(pad.layer)
            if c != "Multi-Layer":
                found.add(c)
    for via in board.vias:
        for lname in (via.start_layer, via.end_layer):
            if lname:
                c = canonical_layer(lname)
                if c != "Multi-Layer":
                    found.add(c)
    if not found:
        return ["Top Layer", "Bottom Layer"]

    def _rank(name: str) -> tuple[int, str]:
        if name == "Top Layer":
            return (-1, name)
        if name == "Bottom Layer":
            return (1, name)
        return (0, name)

    return sorted(found, key=_rank)


def _valid_polygon(
    exterior: tuple[tuple[float, float], ...],
    holes: tuple[tuple[tuple[float, float], ...], ...] = (),
) -> BaseGeometry | None:
    if len(exterior) < 3:
        return None
    valid_holes = [h for h in holes if len(h) >= 3]
    geom = Polygon(exterior, valid_holes)
    if not geom.is_valid:
        geom = geom.buffer(0)
    return None if geom.is_empty else geom


def pad_copper_polygon(pad: Pad) -> BaseGeometry | None:
    """Build the true-polygon copper geometry for a pad (or None for NPTH without copper)."""
    if pad.is_placeholder:
        return None
    if pad.copper_polygons:
        parts = [
            g
            for cp in pad.copper_polygons
            if (g := _valid_polygon(cp.exterior_mm, cp.holes_mm)) is not None
        ]
        if parts:
            merged = shp.union_all(parts)
            if not merged.is_valid:
                merged = merged.buffer(0)
            return None if merged.is_empty else merged
    if (
        not pad.plated
        and pad.drill_mm > 0
        and max(pad.width_mm, pad.height_mm) <= pad.drill_mm + _EPS
    ):
        return None  # bare NPTH: the "pad" is only the hole, there is no copper land
    if pad.width_mm > 0 and pad.height_mm > 0:
        return box(
            pad.x_mm - pad.width_mm / 2.0,
            pad.y_mm - pad.height_mm / 2.0,
            pad.x_mm + pad.width_mm / 2.0,
            pad.y_mm + pad.height_mm / 2.0,
        )
    return None


def pad_drill_polygon(pad: Pad) -> BaseGeometry | None:
    """Build the drill hole geometry for a pad, if any."""
    if pad.is_placeholder:
        return None
    if len(pad.drill_outline_mm) >= 3:
        return _valid_polygon(pad.drill_outline_mm)
    if pad.drill_mm > 0:
        return Point(pad.x_mm, pad.y_mm).buffer(pad.drill_mm / 2.0, quad_segs=_QUAD_SEGS)
    return None


def via_copper_polygon(via: Via) -> BaseGeometry | None:
    if via.pad_mm <= 0:
        return None
    return Point(via.x_mm, via.y_mm).buffer(via.pad_mm / 2.0, quad_segs=_QUAD_SEGS)


def via_drill_polygon(via: Via) -> BaseGeometry | None:
    if via.drill_mm <= 0:
        return None
    return Point(via.x_mm, via.y_mm).buffer(via.drill_mm / 2.0, quad_segs=_QUAD_SEGS)


def trace_polygon(trace: TraceSegment) -> BaseGeometry | None:
    if trace.width_mm <= 0:
        return None
    if trace.start_mm == trace.end_mm:
        return Point(trace.start_mm).buffer(trace.width_mm / 2.0, quad_segs=8)
    return LineString([trace.start_mm, trace.end_mm]).buffer(
        trace.width_mm / 2.0, quad_segs=8, cap_style="round"
    )


def _pad_layers(pad: Pad, all_layers: list[str]) -> frozenset[str]:
    canon = canonical_layer(pad.layer)
    if pad.drill_mm > 0 or canon == "Multi-Layer":
        return frozenset(all_layers)
    if pad.copper_polygons:
        cp_layers = {canonical_layer(cp.layer) for cp in pad.copper_polygons if cp.layer}
        if "Multi-Layer" in cp_layers:
            return frozenset(all_layers)
        if cp_layers:
            return frozenset(cp_layers)
    return frozenset({canon})


def _via_layers(via: Via, all_layers: list[str]) -> frozenset[str]:
    start = canonical_layer(via.start_layer)
    end = canonical_layer(via.end_layer)
    if start == "Multi-Layer" or end == "Multi-Layer":
        return frozenset(all_layers)
    if start in all_layers and end in all_layers:
        i0 = all_layers.index(start)
        i1 = all_layers.index(end)
        lo, hi = min(i0, i1), max(i0, i1)
        return frozenset(all_layers[lo : hi + 1])
    if via.hole_type == "through":
        return frozenset(all_layers)
    return frozenset(all_layers)


def _pad_mask_expansion(pad: Pad, board: BoardGeometry) -> float:
    if pad.solder_mask_expansion_mm is not None:
        return float(pad.solder_mask_expansion_mm)
    if board.design_rules and board.design_rules.solder_mask_expansion_mm is not None:
        return float(board.design_rules.solder_mask_expansion_mm)
    return DEFAULT_SOLDER_MASK_EXPANSION_MM


def _via_mask_expansion(via: Via, board: BoardGeometry) -> float:
    if via.solder_mask_expansion_mm is not None:
        return float(via.solder_mask_expansion_mm)
    if board.design_rules and board.design_rules.via_solder_mask_expansion_mm is not None:
        return float(board.design_rules.via_solder_mask_expansion_mm)
    return DEFAULT_VIA_MASK_EXPANSION_MM


def _query_box(geom: BaseGeometry, margin: float) -> BaseGeometry:
    """Cheap STRtree query window: the envelope of ``geom`` grown by ``margin``."""
    x0, y0, x1, y1 = geom.bounds
    return box(x0 - margin, y0 - margin, x1 + margin, y1 + margin)


def clearance_windows(geometries, margin: float):
    """Conservative STRtree envelopes. Actual clearances use the original copper."""
    x0, y0, x1, y1 = shp.bounds(geometries).T
    return shp.box(x0 - margin, y0 - margin, x1 + margin, y1 + margin)


def _midpoint(geom_a: BaseGeometry, geom_b: BaseGeometry) -> tuple[float, float]:
    if geom_a.intersects(geom_b):
        inter = geom_a.intersection(geom_b)
        if not inter.is_empty:
            pt = inter.representative_point()
            return (float(pt.x), float(pt.y))
    ca = geom_a.centroid
    cb = geom_b.centroid
    return ((float(ca.x) + float(cb.x)) / 2.0, (float(ca.y) + float(cb.y)) / 2.0)


def _component_body_polygons(comp: Component) -> list[tuple[str, BaseGeometry]]:
    """Extract Layer 48 / filled component body polygons per outer side."""
    comp_side = layer_side(comp.layer) or "top"
    selected = []
    for g in comp.footprint_graphics:
        if not g.paths_mm:
            continue
        token = (g.layer or "").lower().replace(" ", "").replace("_", "").replace("-", "")
        if "silk" not in token and any(tok in token for tok in _BODY_LAYER_TOKENS):
            selected.append(g)
    if not selected:
        return []

    by_side: dict[str, list[BaseGeometry]] = defaultdict(list)
    for g in selected:
        g_side = layer_side(g.layer)
        side = g_side if g_side in {"top", "bottom"} else comp_side
        for path in g.paths_mm:
            if len(path) >= 3:
                poly = _valid_polygon(path)
                if poly is not None:
                    by_side[side].append(poly)
            elif len(path) == 2 and g.width_mm > 0:
                seg = LineString(path).buffer(g.width_mm / 2.0, quad_segs=6)
                if not seg.is_empty:
                    by_side[side].append(seg)

    out: list[tuple[str, BaseGeometry]] = []
    for side, geoms in sorted(by_side.items()):
        merged = shp.union_all(geoms)
        if not merged.is_valid:
            merged = merged.buffer(0)
        if not merged.is_empty:
            out.append((side, merged))
    return out


def _collect_bodies(
    board: BoardGeometry, body_outlines: BodyOutlines | None
) -> list[tuple[str, str, BaseGeometry]]:
    """Return ``(refdes, side, body)`` from explicit outlines, else from IR graphics."""
    explicit = dict(body_outlines or {})
    sides = {
        c.refdes: "bottom" if layer_side(c.layer) == "bottom" else "top" for c in board.components
    }
    out: list[tuple[str, str, BaseGeometry]] = []
    for refdes in sorted(explicit):
        rings = [g for ring in explicit[refdes] if (g := _valid_polygon(tuple(ring)))]
        if rings:
            out.append((refdes, sides.get(refdes, "top"), shp.union_all(rings)))
    for comp in board.components:
        if comp.refdes in explicit:
            continue
        out.extend((comp.refdes, side, g) for side, g in _component_body_polygons(comp))
    return out


@dataclass(frozen=True, slots=True)
class _PadItem:
    idx: int
    pad: Pad
    geom: BaseGeometry
    layers: frozenset[str]
    outer_sides: frozenset[str]
    mask_geom: BaseGeometry | None


@dataclass(frozen=True, slots=True)
class _ViaItem:
    idx: int
    via: Via
    geom: BaseGeometry
    layers: frozenset[str]
    outer_sides: frozenset[str]
    untented: bool
    mask_geom: BaseGeometry | None


@dataclass(frozen=True, slots=True)
class _HoleItem:
    idx: int
    geom: BaseGeometry
    layers: frozenset[str]
    net: str
    refdes: str
    pin: str
    kind: str  # "pad_hole" | "via_hole"
    pad_idx: int | None
    x_mm: float
    y_mm: float


@dataclass(frozen=True, slots=True)
class _TraceItem:
    idx: int
    trace: TraceSegment
    geom: BaseGeometry
    layer: str


@dataclass(frozen=True, slots=True)
class _PolyItem:
    idx: int
    poly: CopperPolygon
    geom: BaseGeometry
    layers: frozenset[str]


def _outer_sides_for_layers(layers: frozenset[str]) -> frozenset[str]:
    sides: set[str] = set()
    for lname in layers:
        s = layer_side(lname)
        if s == "top":
            sides.add("top")
        elif s == "bottom":
            sides.add("bottom")
        elif s == "both":
            sides.update(("top", "bottom"))
    return frozenset(sides)


def physical_vias(board: BoardGeometry) -> list[Via]:
    """THT connectivity proxies have no independent copper, mask or drill."""
    return [via for via in board.vias if not via.is_tht_pad]


def _resolve_thresholds(board: BoardGeometry, rules: Mapping[str, Any] | None) -> dict[str, float]:
    out = dict(DEFAULT_PADCHECK_RULES)
    ota_rules = get_ota_domain("numeric_rules").get("padcheck_rules")
    if ota_rules:
        for key in DEFAULT_PADCHECK_RULES:
            if key in ota_rules and ota_rules[key] is not None:
                out[key] = float(ota_rules[key])
    dr = board.design_rules
    # A board minimum replaces both fallback limits. Keep an advisory band
    # only when explicitly requested, even on dense boards.
    if dr and dr.min_clearance_mm and dr.min_clearance_mm > 0:
        for key in (
            "short_error_mm",
            "short_warn_mm",
            "pad_via_error_mm",
            "track_clear_error_mm",
            "track_clear_warn_mm",
        ):
            out[key] = dr.min_clearance_mm
    if dr and dr.hole_clearance_mm and dr.hole_clearance_mm > 0:
        out["hole_hole_error_mm"] = dr.hole_clearance_mm
    for level in ("error", "warn"):
        key = f"track_clear_{level}_mm"
        gap = dr.track_to_track_mm if dr else None
        out[f"track_pair_{level}_mm"] = gap if gap and gap > 0 else out[key]
    for key in DEFAULT_PADCHECK_RULES:
        if rules and rules.get(key) is not None:
            out[key] = float(rules[key])
            if key.startswith("track_clear_"):
                out[key.replace("track_clear_", "track_pair_")] = out[key]
    return out


def report_missing_pad_geometry(report: GateReport, board: BoardGeometry) -> None:
    """Keep logical pin records inspectable without claiming a geometric check."""
    unresolved = [
        {"pad": f"{p.refdes}.{p.pin}", "net": p.net} for p in board.pads if p.is_placeholder
    ]
    if not unresolved:
        return
    report.skip(
        "pad_geometry",
        f"{len(unresolved)} pad records lack footprint geometry. "
        "Re-export with the footprint library and repeat the check.",
    )
    report.summary(unresolved_pad_records=len(unresolved))
    report.set_extra(unresolved_pads=unresolved)


def run_padcheck(
    board: BoardGeometry,
    *,
    strict: bool = False,
    rules: Mapping[str, Any] | None = None,
    body_outlines: BodyOutlines | None = None,
) -> dict[str, Any]:
    """Run true-polygon 2D pad, via, drill, mask, body, cutout, and track checks.

    ``body_outlines`` maps a refdes to closed Layer 48 body rings in board mm
    (Y-up). The board IR only keeps body graphics whose ``FootprintGraphic.layer``
    names a body layer (contains ``48``/``body``/``componentshape``); the JLC
    adapter currently folds Layer 48 into copper-side names or drops it when
    silkscreen exists, so callers with real body polygons should pass them here.
    Explicit outlines replace the IR-derived body of that component.
    """
    cfg = _resolve_thresholds(board, rules)
    report = GateReport(
        "padcheck",
        scope=(
            "True-polygon 2D pad/via/drill/mask/body/cutout/track clearance checks "
            "using Shapely STRtree (non-destructive local precheck)."
        ),
        strict=strict,
    )

    report_missing_pad_geometry(report, board)
    all_layers = ordered_copper_layers(board)

    # 1. Build pad, via, hole, trace items
    pad_items: list[_PadItem] = []
    hole_items: list[_HoleItem] = []

    for idx, pad in enumerate(checked(board.pads)):
        layers = _pad_layers(pad, all_layers)
        outer_sides = _outer_sides_for_layers(layers)
        copper_geom = pad_copper_polygon(pad)
        if copper_geom is not None:
            exp = _pad_mask_expansion(pad, board)
            mask_geom = copper_geom.buffer(exp, quad_segs=8)
            if mask_geom.is_empty:
                mask_geom = None
            pad_items.append(
                _PadItem(
                    idx=idx,
                    pad=pad,
                    geom=copper_geom,
                    layers=layers,
                    outer_sides=outer_sides,
                    mask_geom=mask_geom,
                )
            )
        drill_geom = pad_drill_polygon(pad)
        if drill_geom is not None:
            hole_items.append(
                _HoleItem(
                    idx=len(hole_items),
                    geom=drill_geom,
                    layers=frozenset(all_layers),
                    net=pad.net,
                    refdes=pad.refdes,
                    pin=pad.pin,
                    kind="pad_hole",
                    pad_idx=idx,
                    x_mm=pad.x_mm,
                    y_mm=pad.y_mm,
                )
            )

    via_items: list[_ViaItem] = []
    for idx, via in enumerate(checked(physical_vias(board))):
        layers = _via_layers(via, all_layers)
        outer_sides = _outer_sides_for_layers(layers)
        copper_geom = via_copper_polygon(via)
        via_exp = _via_mask_expansion(via, board)
        untented = via_exp >= 0.0
        if copper_geom is not None:
            mask_geom = copper_geom.buffer(via_exp, quad_segs=8) if untented else None
            if mask_geom is not None and mask_geom.is_empty:
                mask_geom = None
            via_items.append(
                _ViaItem(
                    idx=idx,
                    via=via,
                    geom=copper_geom,
                    layers=layers,
                    outer_sides=outer_sides,
                    untented=untented,
                    mask_geom=mask_geom,
                )
            )
        drill_geom = via_drill_polygon(via)
        if drill_geom is not None:
            hole_layers = (
                frozenset(all_layers)
                if via.hole_type == "through" and len(layers) == len(all_layers)
                else layers
            )
            hole_items.append(
                _HoleItem(
                    idx=len(hole_items),
                    geom=drill_geom,
                    layers=hole_layers,
                    net=via.net,
                    refdes="",
                    pin="",
                    kind="via_hole",
                    pad_idx=None,
                    x_mm=via.x_mm,
                    y_mm=via.y_mm,
                )
            )

    trace_items: list[_TraceItem] = []
    for idx, trace in enumerate(checked(board.traces)):
        geom = trace_polygon(trace)
        if geom is not None:
            trace_items.append(
                _TraceItem(idx=idx, trace=trace, geom=geom, layer=canonical_layer(trace.layer))
            )

    poly_items: list[_PolyItem] = []
    for idx, cpoly in enumerate(checked(board.polygons)):
        geom = _valid_polygon(cpoly.exterior_mm, cpoly.holes_mm)
        if geom is not None:
            canon = canonical_layer(cpoly.layer)
            p_layers = frozenset(all_layers) if canon == "Multi-Layer" else frozenset({canon})
            poly_items.append(_PolyItem(idx=idx, poly=cpoly, geom=geom, layers=p_layers))

    gate_step("model", "clearance")
    # 2. Pad-to-Pad checks (SAME_NET_OVERLAP, SAME_NET_GAP, SHORT, INTRA)
    if len(pad_items) >= 2:
        pad_geoms = [p.geom for p in pad_items]
        pad_tree = STRtree(pad_geoms)
        query_margin = (
            max(
                cfg["short_error_mm"],
                cfg["intra_error_mm"],
                cfg["short_warn_mm"],
                cfg["same_net_gap_warn_mm"],
                cfg["intra_warn_mm"],
            )
            + 1e-4
        )

        for i, a in enumerate(checked(pad_items)):
            for j in pad_tree.query(_query_box(a.geom, query_margin)):
                j = int(j)
                if j <= i:
                    continue
                b = pad_items[j]
                shared_layers = a.layers & b.layers
                if not shared_layers:
                    continue
                dist = float(a.geom.distance(b.geom))
                overlaps = dist <= _EPS and (
                    a.geom.intersection(b.geom).area > _EPS or a.geom.intersects(b.geom)
                )
                overlap_area = float(a.geom.intersection(b.geom).area) if overlaps else 0.0
                same_comp = bool(a.pad.refdes and a.pad.refdes == b.pad.refdes)
                same_net = are_same_assigned_net(a.pad.net, b.pad.net)
                layer_label = sorted(shared_layers)[0]
                loc = _midpoint(a.geom, b.geom)
                refs = tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r}))
                nets = tuple(sorted({n for n in (a.pad.net, b.pad.net) if n}))

                if same_comp:
                    if a.pad.pin and a.pad.pin == b.pad.pin:
                        continue
                    if dist < cfg["intra_error_mm"] - _EPS:
                        report.error(
                            "INTRA",
                            (
                                f"Intra-component pad clearance on {a.pad.refdes} "
                                f"(pins {a.pad.pin}/{b.pad.pin}) is {dist:.4f} mm "
                                f"(< {cfg['intra_error_mm']:.4f} mm)."
                            ),
                            fix=(
                                "Verify footprint pad pitch or replace with a "
                                "manufacturable footprint."
                            ),
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["intra_error_mm"],
                                "overlap_area_mm2": overlap_area,
                                "pins": [a.pad.pin, b.pad.pin],
                            },
                        )
                    elif dist < cfg["intra_warn_mm"] - _EPS:
                        report.warning(
                            "INTRA",
                            (
                                f"Tight intra-component pad clearance on {a.pad.refdes} "
                                f"(pins {a.pad.pin}/{b.pad.pin}): {dist:.4f} mm "
                                f"(< {cfg['intra_warn_mm']:.4f} mm)."
                            ),
                            fix="Confirm fine-pitch assembly capability and solder mask dam.",
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["intra_warn_mm"],
                                "pins": [a.pad.pin, b.pad.pin],
                            },
                        )
                    continue

                if same_net:
                    if overlaps:
                        report.error(
                            "SAME_NET_OVERLAP",
                            (
                                f"Same-net pads from different components "
                                f"({a.pad.refdes}.{a.pad.pin} and {b.pad.refdes}.{b.pad.pin}, "
                                f"net {a.pad.net}) overlap by {overlap_area:.4f} mm^2."
                            ),
                            fix="Separate the components so their land patterns do not overlap.",
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": 0.0,
                                "overlap_area_mm2": overlap_area,
                            },
                        )
                    elif dist < cfg["same_net_gap_warn_mm"] - _EPS:
                        report.warning(
                            "SAME_NET_GAP",
                            (
                                f"Same-net pads from different components "
                                f"({a.pad.refdes}.{a.pad.pin} and {b.pad.refdes}.{b.pad.pin}, "
                                f"net {a.pad.net}) are only {dist:.4f} mm apart "
                                f"(< {cfg['same_net_gap_warn_mm']:.2f} mm)."
                            ),
                            fix="Increase spacing between components to prevent solder bridging.",
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["same_net_gap_warn_mm"],
                            },
                        )
                else:
                    if overlaps or dist < cfg["short_error_mm"] - _EPS:
                        report.error(
                            "SHORT",
                            (
                                f"Diff-net pads {a.pad.refdes}.{a.pad.pin} "
                                f"({a.pad.net or 'unnetted'}) "
                                f"and {b.pad.refdes}.{b.pad.pin} ({b.pad.net or 'unnetted'}) "
                                f"have clearance {dist:.4f} mm (< {cfg['short_error_mm']:.4f} mm)."
                            ),
                            fix="Move components apart to restore diff-net copper clearance.",
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["short_error_mm"],
                                "overlap_area_mm2": overlap_area,
                            },
                        )
                    elif dist < cfg["short_warn_mm"] - _EPS:
                        report.warning(
                            "SHORT",
                            (
                                f"Tight diff-net pad clearance between {a.pad.refdes}.{a.pad.pin} "
                                f"and {b.pad.refdes}.{b.pad.pin}: {dist:.4f} mm "
                                f"(< {cfg['short_warn_mm']:.4f} mm)."
                            ),
                            fix="Increase spacing between components for additional DFM margin.",
                            refdes=refs,
                            nets=nets,
                            layer=layer_label,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["short_warn_mm"],
                            },
                        )

    # 3. Pad-to-Via checks (PAD_VIA)
    if pad_items and via_items:
        pad_tree = STRtree([p.geom for p in pad_items])
        margin = cfg["pad_via_error_mm"] + 1e-4
        for v in checked(via_items):
            for pi in pad_tree.query(_query_box(v.geom, margin)):
                p = pad_items[int(pi)]
                shared = v.layers & p.layers
                if not shared:
                    continue
                if are_same_assigned_net(v.via.net, p.pad.net):
                    continue
                dist = float(v.geom.distance(p.geom))
                if dist < cfg["pad_via_error_mm"] - _EPS:
                    overlap_area = float(v.geom.intersection(p.geom).area) if dist <= _EPS else 0.0
                    report.error(
                        "PAD_VIA",
                        (
                            f"Diff-net via ({v.via.net or 'unnetted'}) at "
                            f"({v.via.x_mm:.2f}, {v.via.y_mm:.2f}) is {dist:.4f} mm from pad "
                            f"{p.pad.refdes}.{p.pad.pin} ({p.pad.net or 'unnetted'}) "
                            f"(< {cfg['pad_via_error_mm']:.4f} mm)."
                        ),
                        fix="Relocate the via away from the diff-net pad.",
                        refdes=(p.pad.refdes,) if p.pad.refdes else (),
                        nets=tuple(sorted({n for n in (v.via.net, p.pad.net) if n})),
                        layer=sorted(shared)[0],
                        at_mm=_midpoint(v.geom, p.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["pad_via_error_mm"],
                            "overlap_area_mm2": overlap_area,
                        },
                    )

    # 4. Drill hole checks (HOLE_PAD and HOLE_HOLE)
    if hole_items and pad_items:
        pad_tree = STRtree([p.geom for p in pad_items])
        margin = cfg["hole_pad_error_mm"] + 1e-4
        for h in checked(hole_items):
            for pi in pad_tree.query(_query_box(h.geom, margin)):
                p = pad_items[int(pi)]
                if h.pad_idx is not None and h.pad_idx == p.idx:
                    continue
                shared = h.layers & p.layers
                if not shared:
                    continue
                if are_same_assigned_net(h.net, p.pad.net):
                    continue
                dist = float(h.geom.distance(p.geom))
                if dist < cfg["hole_pad_error_mm"] - _EPS:
                    report.error(
                        "HOLE_PAD",
                        (
                            f"Drill hole at ({h.x_mm:.2f}, {h.y_mm:.2f}) is {dist:.4f} mm "
                            f"from diff-net pad {p.pad.refdes}.{p.pad.pin} "
                            f"(< {cfg['hole_pad_error_mm']:.2f} mm)."
                        ),
                        fix=(
                            "Move the drill hole or pad to maintain >= 0.20 mm "
                            "hole-to-copper clearance."
                        ),
                        refdes=tuple(sorted({r for r in (h.refdes, p.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (h.net, p.pad.net) if n})),
                        layer=sorted(shared)[0],
                        at_mm=_midpoint(h.geom, p.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["hole_pad_error_mm"],
                        },
                    )

    if len(hole_items) >= 2:
        hole_tree = STRtree([h.geom for h in hole_items])
        margin = cfg["hole_hole_error_mm"] + 1e-4
        for i, a in enumerate(checked(hole_items)):
            for j in hole_tree.query(_query_box(a.geom, margin)):
                j = int(j)
                if j <= i:
                    continue
                b = hole_items[j]
                if not (a.layers & b.layers):
                    continue
                dist = float(a.geom.distance(b.geom))
                if dist < cfg["hole_hole_error_mm"] - _EPS:
                    report.error(
                        "HOLE_HOLE",
                        (
                            f"Hole-wall clearance between ({a.x_mm:.2f}, {a.y_mm:.2f}) and "
                            f"({b.x_mm:.2f}, {b.y_mm:.2f}) is {dist:.4f} mm "
                            f"(< {cfg['hole_hole_error_mm']:.4f} mm)."
                        ),
                        fix="Increase drill spacing to meet the hole-wall clearance.",
                        refdes=tuple(sorted({r for r in (a.refdes, b.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.net, b.net) if n})),
                        layer="Multi-Layer",
                        at_mm=_midpoint(a.geom, b.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["hole_hole_error_mm"],
                        },
                    )

    # 5. Solder mask dam / merge checks (MASK_MERGE, MASK_DAM)
    for side in ("top", "bottom"):
        side_layer = "Top Layer" if side == "top" else "Bottom Layer"
        openings: list[tuple[BaseGeometry, str, str, str, str]] = []
        # (mask_geom, net, refdes, pin, kind)
        for p in checked(pad_items):
            if side in p.outer_sides and p.mask_geom is not None:
                openings.append((p.mask_geom, p.pad.net, p.pad.refdes, p.pad.pin, "pad"))
        for v in checked(via_items):
            if side in v.outer_sides and v.untented and v.mask_geom is not None:
                openings.append((v.mask_geom, v.via.net, "", "", "via"))
        if len(openings) < 2:
            continue
        tree = STRtree([o[0] for o in openings])
        margin = cfg["mask_dam_warn_mm"] + 1e-4
        for i, (ga, net_a, ref_a, _pin_a, kind_a) in enumerate(checked(openings)):
            for j in tree.query(_query_box(ga, margin)):
                j = int(j)
                if j <= i:
                    continue
                gb, net_b, ref_b, _pin_b, kind_b = openings[j]
                # Like padcheck.js, mask dams inside one footprint are the footprint
                # author's call (fine-pitch ICs); only cross-object pairs are checked.
                if ref_a and ref_a == ref_b:
                    continue
                if are_same_assigned_net(net_a, net_b):
                    continue
                dist = float(ga.distance(gb))
                refs = tuple(sorted({r for r in (ref_a, ref_b) if r}))
                nets = tuple(sorted({n for n in (net_a, net_b) if n}))
                loc = _midpoint(ga, gb)
                if dist <= _EPS and ga.intersects(gb):
                    report.error(
                        "MASK_MERGE",
                        (
                            f"Solder mask openings merge on {side_layer} between "
                            f"{kind_a} ({ref_a or net_a or 'unnetted'}) and "
                            f"{kind_b} ({ref_b or net_b or 'unnetted'})."
                        ),
                        fix=(
                            "Reduce solder mask expansion, tent nearby vias, "
                            "or increase pad spacing."
                        ),
                        refdes=refs,
                        nets=nets,
                        layer=side_layer,
                        at_mm=loc,
                        metrics={
                            "mask_dam_mm": 0.0,
                            "threshold_mm": cfg["mask_dam_warn_mm"],
                        },
                    )
                elif dist < cfg["mask_dam_warn_mm"] - _EPS:
                    report.warning(
                        "MASK_DAM",
                        (
                            f"Narrow solder mask dam ({dist:.4f} mm < "
                            f"{cfg['mask_dam_warn_mm']:.2f} mm) on {side_layer}."
                        ),
                        fix=(
                            "Keep solder mask dam >= 0.10 mm to avoid solder "
                            "bridging during reflow."
                        ),
                        refdes=refs,
                        nets=nets,
                        layer=side_layer,
                        at_mm=loc,
                        metrics={
                            "mask_dam_mm": dist,
                            "threshold_mm": cfg["mask_dam_warn_mm"],
                        },
                    )

    # 6. Layer 48 component body over other component exposed pad or untented via (BODY)
    bodies_checked = 0
    exposed_by_side: dict[str, list[tuple[BaseGeometry, str, str, str, str]]] = {
        "top": [],
        "bottom": [],
    }
    for p in checked(pad_items):
        if p.mask_geom is not None:
            for side in p.outer_sides:
                if side in exposed_by_side:
                    exposed_by_side[side].append(
                        (p.geom, p.pad.refdes, p.pad.pin, p.pad.net, "pad")
                    )
    for v in checked(via_items):
        if v.untented:
            for side in v.outer_sides:
                if side in exposed_by_side:
                    exposed_by_side[side].append((v.geom, "", "", v.via.net, "untented_via"))

    exposed_trees = {
        side: STRtree([item[0] for item in items]) if items else None
        for side, items in exposed_by_side.items()
    }

    for refdes, side, body_geom in _collect_bodies(board, body_outlines):
        bodies_checked += 1
        tree = exposed_trees.get(side)
        if tree is None:
            continue
        items = exposed_by_side[side]
        side_layer = "Top Layer" if side == "top" else "Bottom Layer"
        for idx_hit in tree.query(body_geom):
            exp_geom, other_ref, other_pin, other_net, kind = items[int(idx_hit)]
            if other_ref and other_ref == refdes:
                continue
            if not body_geom.intersects(exp_geom):
                continue
            inter_area = float(body_geom.intersection(exp_geom).area)
            if inter_area <= _EPS:
                continue
            target_desc = (
                f"exposed pad {other_ref}.{other_pin}"
                if kind == "pad"
                else f"untented via ({other_net or 'unnetted'})"
            )
            report.error(
                "BODY",
                (
                    f"Component {refdes} body on {side_layer} overlaps "
                    f"{target_desc} (area {inter_area:.4f} mm^2)."
                ),
                fix=(
                    "Move the component or tent the via beneath the body "
                    "to prevent shorting against the component underside."
                ),
                refdes=tuple(sorted({r for r in (refdes, other_ref) if r})),
                nets=(other_net,) if other_net else (),
                layer=side_layer,
                at_mm=_midpoint(body_geom, exp_geom),
                metrics={"overlap_area_mm2": inter_area, "target_kind": kind},
            )

    gate_step("clearance", "outline")
    # 7. Board outline exterior and internal cutout checks (EDGE, HOLE_EDGE, CUTOUT)
    cutouts_checked = 0
    if board.outline and len(board.outline.exterior_mm) >= 3:
        ext_poly = _valid_polygon(board.outline.exterior_mm)
        cutout_polys = [
            cp for ring in board.outline.cutouts_mm if (cp := _valid_polygon(ring)) is not None
        ]
        cutouts_checked = len(cutout_polys)

        if ext_poly is not None:
            ext_boundary = ext_poly.boundary
            shp.prepare(ext_poly)

            def _check_outline(
                geom: BaseGeometry,
                *,
                is_hole: bool,
                label: str,
                refs: tuple[str, ...],
                nets: tuple[str, ...],
                layer: str,
            ) -> None:
                code_edge = "HOLE_EDGE" if is_hole else "EDGE"
                pt = geom.centroid
                loc = (float(pt.x), float(pt.y))
                if not ext_poly.covers(geom):
                    outside_area = float(geom.difference(ext_poly).area)
                    report.error(
                        code_edge,
                        (
                            f"{label} extends outside board outline "
                            f"(outside area {outside_area:.4f} mm^2)."
                        ),
                        fix="Move the feature inside the board outline with >= 0.20 mm clearance.",
                        refdes=refs,
                        nets=nets,
                        layer=layer,
                        at_mm=loc,
                        metrics={
                            "clearance_mm": 0.0,
                            "outside_area_mm2": outside_area,
                            "threshold_mm": cfg["edge_error_mm"],
                        },
                    )
                else:
                    d_edge = float(geom.distance(ext_boundary))
                    if d_edge < cfg["edge_error_mm"] - _EPS:
                        report.error(
                            code_edge,
                            (
                                f"{label} is only {d_edge:.4f} mm from board edge "
                                f"(< {cfg['edge_error_mm']:.2f} mm)."
                            ),
                            fix="Pull the feature back from the board edge.",
                            refdes=refs,
                            nets=nets,
                            layer=layer,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": d_edge,
                                "threshold_mm": cfg["edge_error_mm"],
                            },
                        )
                    elif d_edge < cfg["edge_warn_mm"] - _EPS:
                        report.warning(
                            code_edge,
                            (
                                f"{label} is {d_edge:.4f} mm from board edge "
                                f"(< {cfg['edge_warn_mm']:.2f} mm)."
                            ),
                            fix=(
                                "Increase board-edge margin to >= 0.20 mm for routing/V-cut safety."
                            ),
                            refdes=refs,
                            nets=nets,
                            layer=layer,
                            at_mm=loc,
                            metrics={
                                "clearance_mm": d_edge,
                                "threshold_mm": cfg["edge_warn_mm"],
                            },
                        )

                for c_idx, cpoly in enumerate(cutout_polys):
                    if geom.intersects(cpoly):
                        inter_area = float(geom.intersection(cpoly).area)
                        report.error(
                            "CUTOUT",
                            f"{label} falls inside or crosses internal cutout #{c_idx + 1}.",
                            fix="Relocate the feature clear of the internal board cutout.",
                            refdes=refs,
                            nets=nets,
                            layer=layer,
                            at_mm=_midpoint(geom, cpoly),
                            metrics={
                                "clearance_mm": 0.0,
                                "overlap_area_mm2": inter_area,
                                "cutout_index": c_idx,
                                "threshold_mm": cfg["edge_error_mm"],
                            },
                        )
                    else:
                        d_cut = float(geom.distance(cpoly.boundary))
                        if d_cut < cfg["edge_error_mm"] - _EPS:
                            report.error(
                                "CUTOUT",
                                (
                                    f"{label} is {d_cut:.4f} mm from internal cutout "
                                    f"#{c_idx + 1} (< {cfg['edge_error_mm']:.2f} mm)."
                                ),
                                fix="Increase clearance to internal board cutout.",
                                refdes=refs,
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": d_cut,
                                    "cutout_index": c_idx,
                                    "threshold_mm": cfg["edge_error_mm"],
                                },
                            )
                        elif d_cut < cfg["edge_warn_mm"] - _EPS:
                            report.warning(
                                "CUTOUT",
                                (
                                    f"{label} is {d_cut:.4f} mm from internal cutout "
                                    f"#{c_idx + 1} (< {cfg['edge_warn_mm']:.2f} mm)."
                                ),
                                fix="Increase clearance to internal cutout to >= 0.20 mm.",
                                refdes=refs,
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": d_cut,
                                    "cutout_index": c_idx,
                                    "threshold_mm": cfg["edge_warn_mm"],
                                },
                            )

            for p in checked(pad_items):
                _check_outline(
                    p.geom,
                    is_hole=False,
                    label=f"Pad {p.pad.refdes}.{p.pad.pin}",
                    refs=(p.pad.refdes,) if p.pad.refdes else (),
                    nets=(p.pad.net,) if p.pad.net else (),
                    layer=canonical_layer(p.pad.layer),
                )
            for v in checked(via_items):
                _check_outline(
                    v.geom,
                    is_hole=False,
                    label=f"Via ({v.via.net or 'unnetted'})",
                    refs=(),
                    nets=(v.via.net,) if v.via.net else (),
                    layer=sorted(v.layers)[0] if v.layers else "Multi-Layer",
                )
            for t in checked(trace_items):
                _check_outline(
                    t.geom,
                    is_hole=False,
                    label=f"Trace ({t.trace.net or 'unnetted'})",
                    refs=(),
                    nets=(t.trace.net,) if t.trace.net else (),
                    layer=t.layer,
                )
            for h in checked(hole_items):
                _check_outline(
                    h.geom,
                    is_hole=True,
                    label=(
                        f"Pad drill {h.refdes}.{h.pin}"
                        if h.kind == "pad_hole"
                        else f"Via drill ({h.net or 'unnetted'})"
                    ),
                    refs=(h.refdes,) if h.refdes else (),
                    nets=(h.net,) if h.net else (),
                    layer="Multi-Layer",
                )
            for cp in checked(poly_items):
                _check_outline(
                    cp.geom,
                    is_hole=False,
                    label=f"Copper polygon ({cp.poly.net or 'unnetted'})",
                    refs=(),
                    nets=(cp.poly.net,) if cp.poly.net else (),
                    layer=sorted(cp.layers)[0] if cp.layers else "Multi-Layer",
                )

    gate_step("outline", "routing")
    # 8. Track clearance checks (TRACK_CLEAR: track-track, track-pad, track-via)
    if trace_items:
        traces_by_layer: dict[str, list[_TraceItem]] = defaultdict(list)
        for t in checked(trace_items):
            traces_by_layer[t.layer].append(t)

        pads_by_layer: dict[str, list[_PadItem]] = defaultdict(list)
        for p in checked(pad_items):
            for lname in p.layers:
                pads_by_layer[lname].append(p)

        vias_by_layer: dict[str, list[_ViaItem]] = defaultdict(list)
        for v in checked(via_items):
            for lname in v.layers:
                vias_by_layer[lname].append(v)

        margin = (
            max(
                cfg["track_clear_warn_mm"],
                cfg["track_clear_error_mm"],
                cfg["track_pair_warn_mm"],
                cfg["track_pair_error_mm"],
            )
            + 1e-4
        )

        for k, (layer, layer_traces) in enumerate(sorted(traces_by_layer.items())):
            study_progress("gate_routing", f"走线净距 · {layer}", k, len(traces_by_layer))
            traces = [t.geom for t in layer_traces]
            windows = clearance_windows(traces, margin)
            if len(layer_traces) >= 2:
                t_tree = STRtree(traces)
                for i, ta in enumerate(checked(layer_traces)):
                    for j in t_tree.query(windows[i]):
                        j = int(j)
                        if j <= i:
                            continue
                        tb = layer_traces[j]
                        if are_same_assigned_net(ta.trace.net, tb.trace.net):
                            continue
                        dist = float(ta.geom.distance(tb.geom))
                        nets = tuple(sorted({n for n in (ta.trace.net, tb.trace.net) if n}))
                        loc = _midpoint(ta.geom, tb.geom)
                        if dist < cfg["track_pair_error_mm"] - _EPS:
                            report.error(
                                "TRACK_CLEAR",
                                (
                                    f"Diff-net track clearance on {layer} is {dist:.4f} mm "
                                    f"(< {cfg['track_pair_error_mm']:.4f} mm)."
                                ),
                                fix="Reroute tracks to meet the specified clearance.",
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_pair_error_mm"],
                                    "pair_kind": "track_track",
                                },
                            )
                        elif dist < cfg["track_pair_warn_mm"] - _EPS:
                            report.warning(
                                "TRACK_CLEAR",
                                (
                                    f"Tight diff-net track clearance on {layer}: {dist:.4f} mm "
                                    f"(< {cfg['track_pair_warn_mm']:.4f} mm)."
                                ),
                                fix="Increase track spacing where space permits.",
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_pair_warn_mm"],
                                    "pair_kind": "track_track",
                                },
                            )

            layer_pads = pads_by_layer.get(layer, [])
            if layer_pads:
                p_tree = STRtree([p.geom for p in layer_pads])
                for ta, window in checked(zip(layer_traces, windows, strict=True)):
                    for pi in p_tree.query(window):
                        p = layer_pads[int(pi)]
                        if are_same_assigned_net(ta.trace.net, p.pad.net):
                            continue
                        dist = float(ta.geom.distance(p.geom))
                        nets = tuple(sorted({n for n in (ta.trace.net, p.pad.net) if n}))
                        loc = _midpoint(ta.geom, p.geom)
                        if dist < cfg["track_clear_error_mm"] - _EPS:
                            report.error(
                                "TRACK_CLEAR",
                                (
                                    f"Track ({ta.trace.net or 'unnetted'}) is {dist:.4f} mm "
                                    f"from diff-net pad {p.pad.refdes}.{p.pad.pin} on {layer} "
                                    f"(< {cfg['track_clear_error_mm']:.4f} mm)."
                                ),
                                fix="Reroute track clear of the diff-net pad.",
                                refdes=(p.pad.refdes,) if p.pad.refdes else (),
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_clear_error_mm"],
                                    "pair_kind": "track_pad",
                                },
                            )
                        elif dist < cfg["track_clear_warn_mm"] - _EPS:
                            report.warning(
                                "TRACK_CLEAR",
                                (
                                    f"Tight track-to-pad clearance on {layer}: {dist:.4f} mm "
                                    f"(< {cfg['track_clear_warn_mm']:.4f} mm)."
                                ),
                                fix="Increase track-to-pad clearance.",
                                refdes=(p.pad.refdes,) if p.pad.refdes else (),
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_clear_warn_mm"],
                                    "pair_kind": "track_pad",
                                },
                            )

            layer_vias = vias_by_layer.get(layer, [])
            if layer_vias:
                v_tree = STRtree([v.geom for v in layer_vias])
                for ta, window in checked(zip(layer_traces, windows, strict=True)):
                    for vi in v_tree.query(window):
                        v = layer_vias[int(vi)]
                        if are_same_assigned_net(ta.trace.net, v.via.net):
                            continue
                        dist = float(ta.geom.distance(v.geom))
                        nets = tuple(sorted({n for n in (ta.trace.net, v.via.net) if n}))
                        loc = _midpoint(ta.geom, v.geom)
                        if dist < cfg["track_clear_error_mm"] - _EPS:
                            report.error(
                                "TRACK_CLEAR",
                                (
                                    f"Track ({ta.trace.net or 'unnetted'}) is {dist:.4f} mm "
                                    f"from diff-net via on {layer} "
                                    f"(< {cfg['track_clear_error_mm']:.4f} mm)."
                                ),
                                fix="Reroute track clear of the diff-net via.",
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_clear_error_mm"],
                                    "pair_kind": "track_via",
                                },
                            )
                        elif dist < cfg["track_clear_warn_mm"] - _EPS:
                            report.warning(
                                "TRACK_CLEAR",
                                (
                                    f"Tight track-to-via clearance on {layer}: {dist:.4f} mm "
                                    f"(< {cfg['track_clear_warn_mm']:.4f} mm)."
                                ),
                                fix="Increase track-to-via clearance.",
                                nets=nets,
                                layer=layer,
                                at_mm=loc,
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_clear_warn_mm"],
                                    "pair_kind": "track_via",
                                },
                            )

    # 9. Copper polygon diff-net clearance checks (SHORT / PAD_VIA / TRACK_CLEAR / POUR_CLEAR)
    if poly_items:
        polys_by_layer: dict[str, list[_PolyItem]] = defaultdict(list)
        for cp in checked(poly_items):
            for lname in cp.layers:
                polys_by_layer[lname].append(cp)
        p_by_ly: dict[str, list[_PadItem]] = defaultdict(list)
        for p in checked(pad_items):
            for lname in p.layers:
                p_by_ly[lname].append(p)
        v_by_ly: dict[str, list[_ViaItem]] = defaultdict(list)
        for v in checked(via_items):
            for lname in v.layers:
                v_by_ly[lname].append(v)
        t_by_ly: dict[str, list[_TraceItem]] = defaultdict(list)
        for t in checked(trace_items):
            t_by_ly[t.layer].append(t)

        poly_margin = (
            max(
                cfg["short_error_mm"],
                cfg["short_warn_mm"],
                cfg["pad_via_error_mm"],
                cfg["track_clear_error_mm"],
                cfg["track_clear_warn_mm"],
            )
            + 1e-4
        )

        for layer, lpolys in sorted(polys_by_layer.items()):
            p_geoms = [cp.geom for cp in lpolys]
            p_windows = clearance_windows(p_geoms, poly_margin)

            if len(lpolys) >= 2:
                cp_tree = STRtree(p_geoms)
                for i, ca in enumerate(checked(lpolys)):
                    for j in cp_tree.query(p_windows[i]):
                        j = int(j)
                        if j <= i:
                            continue
                        cb = lpolys[j]
                        if are_same_assigned_net(ca.poly.net, cb.poly.net):
                            continue
                        dist = float(ca.geom.distance(cb.geom))
                        if dist < cfg["short_error_mm"] - _EPS:
                            overlap_area = (
                                float(ca.geom.intersection(cb.geom).area) if dist <= _EPS else 0.0
                            )
                            report.error(
                                "SHORT",
                                (
                                    f"Diff-net copper polygons ({ca.poly.net or 'unnetted'} / "
                                    f"{cb.poly.net or 'unnetted'}) on {layer} have clearance "
                                    f"{dist:.4f} mm (< {cfg['short_error_mm']:.4f} mm)."
                                ),
                                fix="Rebuild copper pours or increase polygon clearance.",
                                nets=tuple(sorted({n for n in (ca.poly.net, cb.poly.net) if n})),
                                layer=layer,
                                at_mm=_midpoint(ca.geom, cb.geom),
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["short_error_mm"],
                                    "overlap_area_mm2": overlap_area,
                                    "pair_kind": "pour_pour",
                                },
                            )

            lpads = p_by_ly.get(layer, [])
            if lpads:
                lp_tree = STRtree([p.geom for p in lpads])
                for ca, win in checked(zip(lpolys, p_windows, strict=True)):
                    for pi in lp_tree.query(win):
                        p = lpads[int(pi)]
                        if are_same_assigned_net(ca.poly.net, p.pad.net):
                            continue
                        dist = float(ca.geom.distance(p.geom))
                        if dist < cfg["short_error_mm"] - _EPS:
                            overlap_area = (
                                float(ca.geom.intersection(p.geom).area) if dist <= _EPS else 0.0
                            )
                            report.error(
                                "SHORT",
                                (
                                    f"Copper polygon ({ca.poly.net or 'unnetted'}) is "
                                    f"{dist:.4f} mm from diff-net pad {p.pad.refdes}.{p.pad.pin} "
                                    f"on {layer} (< {cfg['short_error_mm']:.4f} mm)."
                                ),
                                fix="Rebuild copper pour or clear polygon away from diff-net pad.",
                                refdes=(p.pad.refdes,) if p.pad.refdes else (),
                                nets=tuple(sorted({n for n in (ca.poly.net, p.pad.net) if n})),
                                layer=layer,
                                at_mm=_midpoint(ca.geom, p.geom),
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["short_error_mm"],
                                    "overlap_area_mm2": overlap_area,
                                    "pair_kind": "pour_pad",
                                },
                            )

            lvias = v_by_ly.get(layer, [])
            if lvias:
                lv_tree = STRtree([v.geom for v in lvias])
                for ca, win in checked(zip(lpolys, p_windows, strict=True)):
                    for vi in lv_tree.query(win):
                        v = lvias[int(vi)]
                        if are_same_assigned_net(ca.poly.net, v.via.net):
                            continue
                        dist = float(ca.geom.distance(v.geom))
                        if dist < cfg["pad_via_error_mm"] - _EPS:
                            overlap_area = (
                                float(ca.geom.intersection(v.geom).area) if dist <= _EPS else 0.0
                            )
                            report.error(
                                "PAD_VIA",
                                (
                                    f"Copper polygon ({ca.poly.net or 'unnetted'}) is "
                                    f"{dist:.4f} mm from diff-net via on {layer} "
                                    f"(< {cfg['pad_via_error_mm']:.4f} mm)."
                                ),
                                fix="Rebuild copper pour around diff-net via antipad.",
                                nets=tuple(sorted({n for n in (ca.poly.net, v.via.net) if n})),
                                layer=layer,
                                at_mm=_midpoint(ca.geom, v.geom),
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["pad_via_error_mm"],
                                    "overlap_area_mm2": overlap_area,
                                    "pair_kind": "pour_via",
                                },
                            )

            ltraces = t_by_ly.get(layer, [])
            if ltraces:
                lt_tree = STRtree([t.geom for t in ltraces])
                for ca, win in checked(zip(lpolys, p_windows, strict=True)):
                    for ti in lt_tree.query(win):
                        ta = ltraces[int(ti)]
                        if are_same_assigned_net(ca.poly.net, ta.trace.net):
                            continue
                        dist = float(ca.geom.distance(ta.geom))
                        if dist < cfg["track_clear_error_mm"] - _EPS:
                            report.error(
                                "TRACK_CLEAR",
                                (
                                    f"Copper polygon ({ca.poly.net or 'unnetted'}) is "
                                    f"{dist:.4f} mm from diff-net track "
                                    f"({ta.trace.net or 'unnetted'}) "
                                    f"on {layer} (< {cfg['track_clear_error_mm']:.4f} mm)."
                                ),
                                fix=(
                                    "Rebuild copper pour or clear polygon away from diff-net track."
                                ),
                                nets=tuple(sorted({n for n in (ca.poly.net, ta.trace.net) if n})),
                                layer=layer,
                                at_mm=_midpoint(ca.geom, ta.geom),
                                metrics={
                                    "clearance_mm": dist,
                                    "threshold_mm": cfg["track_clear_error_mm"],
                                    "pair_kind": "pour_track",
                                },
                            )

    gate_step("routing", "results")
    report.summary(
        pads_checked=len(pad_items),
        vias_checked=len(via_items),
        holes_checked=len(hole_items),
        traces_checked=len(trace_items),
        bodies_checked=bodies_checked,
        cutouts_checked=cutouts_checked,
    )
    return report.build()


__all__ = [
    "DEFAULT_PADCHECK_RULES",
    "DEFAULT_SOLDER_MASK_EXPANSION_MM",
    "DEFAULT_VIA_MASK_EXPANSION_MM",
    "canonical_layer",
    "layer_side",
    "ordered_copper_layers",
    "pad_copper_polygon",
    "pad_drill_polygon",
    "report_missing_pad_geometry",
    "run_padcheck",
    "trace_polygon",
    "via_copper_polygon",
    "via_drill_polygon",
]
