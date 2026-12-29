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
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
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
_TRACE_BUFFER_CHUNK = 1024
_QUERY_CHUNK = 512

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


def _batch_clearance_pairs(
    query_geoms: np.ndarray,
    query_windows: np.ndarray,
    target_tree: STRtree,
    target_geoms: np.ndarray,
    max_dist: float,
    *,
    self_query: bool = False,
    pair_filter: Callable[[int, int], bool] | None = None,
    inclusive_max: bool = False,
    use_dwithin: bool = False,
) -> Iterator[tuple[int, int, float]]:
    """Query ``target_tree`` in chunks, pre-filter pairs, and yield sorted hits."""
    n_queries = len(query_windows)
    for first in checked(range(0, n_queries, _QUERY_CHUNK)):
        rows, cols = target_tree.query(query_windows[first : first + _QUERY_CHUNK])
        if rows.size == 0:
            continue
        rows = rows + first
        if self_query:
            mask = cols > rows
            rows = rows[mask]
            cols = cols[mask]
            if rows.size == 0:
                continue

        if pair_filter is not None:
            kept_i: list[int] = []
            kept_j: list[int] = []
            for i, j in zip(rows.tolist(), cols.tolist(), strict=True):
                if pair_filter(i, j):
                    kept_i.append(i)
                    kept_j.append(j)
            if not kept_i:
                continue
            cand_i = np.asarray(kept_i, dtype=np.intp)
            cand_j = np.asarray(kept_j, dtype=np.intp)
        else:
            cand_i = rows
            cand_j = cols

        if use_dwithin:
            near_mask = shp.dwithin(query_geoms[cand_i], target_geoms[cand_j], max_dist + _EPS)
            if not np.any(near_mask):
                continue
            cand_i = cand_i[near_mask]
            cand_j = cand_j[near_mask]

        dists = shp.distance(query_geoms[cand_i], target_geoms[cand_j])
        hit_mask = dists <= max_dist if inclusive_max else dists < max_dist
        if not np.any(hit_mask):
            continue
        hit_i = cand_i[hit_mask]
        hit_j = cand_j[hit_mask]
        hit_d = dists[hit_mask]
        order = np.lexsort((hit_j, hit_i))
        for k in order.tolist():
            yield int(hit_i[k]), int(hit_j[k]), float(hit_d[k])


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
        c.refdes: "bottom" if layer_side(c.layer) == "bottom" else "top"
        for c in board.components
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
        for key in ("short_error_mm", "short_warn_mm", "pad_via_error_mm",
                    "track_clear_error_mm", "track_clear_warn_mm"):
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
            hole_layers = frozenset(all_layers) if via.hole_type == "through" and len(layers) == len(all_layers) else layers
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
    traces_seq = board.traces
    for first in checked(range(0, len(traces_seq), _TRACE_BUFFER_CHUNK)):
        batch = traces_seq[first : first + _TRACE_BUFFER_CHUNK]
        normal_pos: list[int] = []
        normal_coords: list[tuple[tuple[float, float], tuple[float, float]]] = []
        normal_radii: list[float] = []
        for offset, trace in enumerate(batch):
            if trace.width_mm <= 0:
                continue
            if trace.start_mm != trace.end_mm:
                normal_pos.append(offset)
                normal_coords.append((trace.start_mm, trace.end_mm))
                normal_radii.append(trace.width_mm / 2.0)

        batch_geoms: list[BaseGeometry | None] = [None] * len(batch)
        if normal_pos:
            lines = shp.linestrings(normal_coords)
            buffered = shp.buffer(lines, normal_radii, quad_segs=8, cap_style="round")
            for pos, geom in zip(normal_pos, buffered, strict=True):
                batch_geoms[pos] = geom

        for offset, trace in enumerate(batch):
            if trace.width_mm <= 0:
                continue
            geom = batch_geoms[offset]
            if geom is None:
                geom = trace_polygon(trace)
            if geom is not None:
                trace_items.append(
                    _TraceItem(
                        idx=first + offset,
                        trace=trace,
                        geom=geom,
                        layer=canonical_layer(trace.layer),
                    )
                )

    poly_items: list[_PolyItem] = []
    for idx, cpoly in enumerate(checked(board.polygons)):
        geom = _valid_polygon(cpoly.exterior_mm, cpoly.holes_mm)
        if geom is not None:
            canon = canonical_layer(cpoly.layer)
            p_layers = frozenset(all_layers) if canon == "Multi-Layer" else frozenset({canon})
            poly_items.append(_PolyItem(idx=idx, poly=cpoly, geom=geom, layers=p_layers))

    gate_step("model", "clearance")
    pad_geoms = np.asarray([p.geom for p in pad_items], dtype=object) if pad_items else None
    pad_tree = STRtree(pad_geoms) if pad_geoms is not None else None

    # 2. Pad-to-Pad checks (SAME_NET_OVERLAP, SAME_NET_GAP, SHORT, INTRA)
    if len(pad_items) >= 2 and pad_geoms is not None and pad_tree is not None:
        max_pad_thresh = max(
            cfg["short_error_mm"],
            cfg["intra_error_mm"],
            cfg["short_warn_mm"],
            cfg["same_net_gap_warn_mm"],
            cfg["intra_warn_mm"],
        )
        query_margin = max_pad_thresh + 1e-4
        pad_windows = clearance_windows(pad_geoms, query_margin)

        def _pad_pair_ok(i: int, j: int) -> bool:
            a = pad_items[i]
            b = pad_items[j]
            if not (a.layers & b.layers):
                return False
            return not (
                a.pad.refdes
                and a.pad.refdes == b.pad.refdes
                and a.pad.pin
                and a.pad.pin == b.pad.pin
            )

        for i, j, dist in _batch_clearance_pairs(
            pad_geoms,
            pad_windows,
            pad_tree,
            pad_geoms,
            max(max_pad_thresh, _EPS),
            self_query=True,
            pair_filter=_pad_pair_ok,
            inclusive_max=True,
        ):
            a = pad_items[i]
            b = pad_items[j]
            same_comp = bool(a.pad.refdes and a.pad.refdes == b.pad.refdes)

            if same_comp:
                if dist < cfg["intra_error_mm"] - _EPS:
                    overlaps = dist <= _EPS and a.geom.intersects(b.geom)
                    overlap_area = float(a.geom.intersection(b.geom).area) if overlaps else 0.0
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
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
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
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["intra_warn_mm"],
                            "pins": [a.pad.pin, b.pad.pin],
                        },
                    )
                continue

            same_net = are_same_assigned_net(a.pad.net, b.pad.net)
            overlaps = dist <= _EPS and a.geom.intersects(b.geom)

            if same_net:
                if overlaps:
                    overlap_area = float(a.geom.intersection(b.geom).area)
                    report.error(
                        "SAME_NET_OVERLAP",
                        (
                            f"Same-net pads from different components "
                            f"({a.pad.refdes}.{a.pad.pin} and {b.pad.refdes}.{b.pad.pin}, "
                            f"net {a.pad.net}) overlap by {overlap_area:.4f} mm^2."
                        ),
                        fix="Separate the components so their land patterns do not overlap.",
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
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
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["same_net_gap_warn_mm"],
                        },
                    )
            else:
                if overlaps or dist < cfg["short_error_mm"] - _EPS:
                    overlap_area = float(a.geom.intersection(b.geom).area) if overlaps else 0.0
                    report.error(
                        "SHORT",
                        (
                            f"Diff-net pads {a.pad.refdes}.{a.pad.pin} "
                            f"({a.pad.net or 'unnetted'}) "
                            f"and {b.pad.refdes}.{b.pad.pin} ({b.pad.net or 'unnetted'}) "
                            f"have clearance {dist:.4f} mm (< {cfg['short_error_mm']:.4f} mm)."
                        ),
                        fix="Move components apart to restore diff-net copper clearance.",
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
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
                        refdes=tuple(sorted({r for r in (a.pad.refdes, b.pad.refdes) if r})),
                        nets=tuple(sorted({n for n in (a.pad.net, b.pad.net) if n})),
                        layer=sorted(a.layers & b.layers)[0],
                        at_mm=_midpoint(a.geom, b.geom),
                        metrics={
                            "clearance_mm": dist,
                            "threshold_mm": cfg["short_warn_mm"],
                        },
                    )

    # 3. Pad-to-Via checks (PAD_VIA)
    if pad_items and via_items and pad_geoms is not None and pad_tree is not None:
        via_geoms = np.asarray([v.geom for v in via_items], dtype=object)
        margin = cfg["pad_via_error_mm"] + 1e-4
        via_windows = clearance_windows(via_geoms, margin)

        def _via_pad_ok(vi: int, pi: int) -> bool:
            v = via_items[vi]
            p = pad_items[pi]
            return bool(v.layers & p.layers) and not are_same_assigned_net(v.via.net, p.pad.net)

        for vi, pi, dist in _batch_clearance_pairs(
            via_geoms,
            via_windows,
            pad_tree,
            pad_geoms,
            cfg["pad_via_error_mm"] - _EPS,
            pair_filter=_via_pad_ok,
        ):
            v = via_items[vi]
            p = pad_items[pi]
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
                layer=sorted(v.layers & p.layers)[0],
                at_mm=_midpoint(v.geom, p.geom),
                metrics={
                    "clearance_mm": dist,
                    "threshold_mm": cfg["pad_via_error_mm"],
                    "overlap_area_mm2": overlap_area,
                },
            )

    # 4. Drill hole checks (HOLE_PAD and HOLE_HOLE)
    hole_geoms = np.asarray([h.geom for h in hole_items], dtype=object) if hole_items else None
    if hole_geoms is not None and pad_geoms is not None and pad_tree is not None:
        margin = cfg["hole_pad_error_mm"] + 1e-4
        hole_pad_windows = clearance_windows(hole_geoms, margin)

        def _hole_pad_ok(hi: int, pi: int) -> bool:
            h = hole_items[hi]
            p = pad_items[pi]
            if h.pad_idx is not None and h.pad_idx == p.idx:
                return False
            return bool(h.layers & p.layers) and not are_same_assigned_net(h.net, p.pad.net)

        for hi, pi, dist in _batch_clearance_pairs(
            hole_geoms,
            hole_pad_windows,
            pad_tree,
            pad_geoms,
            cfg["hole_pad_error_mm"] - _EPS,
            pair_filter=_hole_pad_ok,
        ):
            h = hole_items[hi]
            p = pad_items[pi]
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
                layer=sorted(h.layers & p.layers)[0],
                at_mm=_midpoint(h.geom, p.geom),
                metrics={
                    "clearance_mm": dist,
                    "threshold_mm": cfg["hole_pad_error_mm"],
                },
            )

    if len(hole_items) >= 2 and hole_geoms is not None:
        hole_tree = STRtree(hole_geoms)
        margin = cfg["hole_hole_error_mm"] + 1e-4
        hole_windows = clearance_windows(hole_geoms, margin)

        def _hole_hole_ok(i: int, j: int) -> bool:
            return bool(hole_items[i].layers & hole_items[j].layers)

        for i, j, dist in _batch_clearance_pairs(
            hole_geoms,
            hole_windows,
            hole_tree,
            hole_geoms,
            cfg["hole_hole_error_mm"] - _EPS,
            self_query=True,
            pair_filter=_hole_hole_ok,
        ):
            a = hole_items[i]
            b = hole_items[j]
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
        open_geoms = np.asarray([o[0] for o in openings], dtype=object)
        tree = STRtree(open_geoms)
        margin = cfg["mask_dam_warn_mm"] + 1e-4
        open_windows = clearance_windows(open_geoms, margin)

        def _mask_pair_ok(i: int, j: int, rows=openings) -> bool:
            _, net_a, ref_a, _, _ = rows[i]
            _, net_b, ref_b, _, _ = rows[j]
            # Like padcheck.js, mask dams inside one footprint are the footprint
            # author's call (fine-pitch ICs); only cross-object pairs are checked.
            if ref_a and ref_a == ref_b:
                return False
            return not are_same_assigned_net(net_a, net_b)

        for i, j, dist in _batch_clearance_pairs(
            open_geoms,
            open_windows,
            tree,
            open_geoms,
            max(cfg["mask_dam_warn_mm"], _EPS),
            self_query=True,
            pair_filter=_mask_pair_ok,
            inclusive_max=True,
        ):
            ga, net_a, ref_a, _pin_a, kind_a = openings[i]
            gb, net_b, ref_b, _pin_b, kind_b = openings[j]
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
                    refdes=tuple(sorted({r for r in (ref_a, ref_b) if r})),
                    nets=tuple(sorted({n for n in (net_a, net_b) if n})),
                    layer=side_layer,
                    at_mm=_midpoint(ga, gb),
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
                    refdes=tuple(sorted({r for r in (ref_a, ref_b) if r})),
                    nets=tuple(sorted({n for n in (net_a, net_b) if n})),
                    layer=side_layer,
                    at_mm=_midpoint(ga, gb),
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
    traces_by_layer: dict[str, list[_TraceItem]] = defaultdict(list)
    pads_by_layer: dict[str, list[_PadItem]] = defaultdict(list)
    vias_by_layer: dict[str, list[_ViaItem]] = defaultdict(list)
    if trace_items or poly_items:
        for t in checked(trace_items):
            traces_by_layer[t.layer].append(t)
        for p in checked(pad_items):
            for lname in p.layers:
                pads_by_layer[lname].append(p)
        for v in checked(via_items):
            for lname in v.layers:
                vias_by_layer[lname].append(v)

    trace_layer_cache: dict[str, tuple[np.ndarray, STRtree]] = {}
    pad_layer_cache: dict[str, tuple[np.ndarray, STRtree]] = {}
    via_layer_cache: dict[str, tuple[np.ndarray, STRtree]] = {}

    def _layer_geoms_tree(
        layer: str,
        items: list[Any],
        cache: dict[str, tuple[np.ndarray, STRtree]],
    ) -> tuple[np.ndarray, STRtree]:
        cached = cache.get(layer)
        if cached is None:
            geoms = np.asarray([item.geom for item in items], dtype=object)
            cached = (geoms, STRtree(geoms))
            cache[layer] = cached
        return cached

    # 8. Track clearance checks (TRACK_CLEAR: track-track, track-pad, track-via)
    if trace_items:
        max_track_pair_thresh = max(cfg["track_pair_error_mm"], cfg["track_pair_warn_mm"])
        max_track_clear_thresh = max(cfg["track_clear_error_mm"], cfg["track_clear_warn_mm"])
        margin = max(max_track_pair_thresh, max_track_clear_thresh) + 1e-4

        for k, (layer, layer_traces) in enumerate(sorted(traces_by_layer.items())):
            study_progress("gate_routing", f"走线净距 · {layer}", k, len(traces_by_layer))
            if len(layer_traces) >= 2:
                t_geoms, t_tree = _layer_geoms_tree(layer, layer_traces, trace_layer_cache)
            else:
                t_geoms = np.asarray([t.geom for t in layer_traces], dtype=object)
                t_tree = None
            windows = clearance_windows(t_geoms, margin)

            if t_tree is not None:
                def _track_track_ok(i: int, j: int, rows=layer_traces) -> bool:
                    return not are_same_assigned_net(rows[i].trace.net, rows[j].trace.net)

                for i, j, dist in _batch_clearance_pairs(
                    t_geoms,
                    windows,
                    t_tree,
                    t_geoms,
                    max_track_pair_thresh - _EPS,
                    self_query=True,
                    pair_filter=_track_track_ok,
                ):
                    ta = layer_traces[i]
                    tb = layer_traces[j]
                    if dist < cfg["track_pair_error_mm"] - _EPS:
                        report.error(
                            "TRACK_CLEAR",
                            (
                                f"Diff-net track clearance on {layer} is {dist:.4f} mm "
                                f"(< {cfg['track_pair_error_mm']:.4f} mm)."
                            ),
                            fix="Reroute tracks to meet the specified clearance.",
                            nets=tuple(sorted({n for n in (ta.trace.net, tb.trace.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, tb.geom),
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
                            nets=tuple(sorted({n for n in (ta.trace.net, tb.trace.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, tb.geom),
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["track_pair_warn_mm"],
                                "pair_kind": "track_track",
                            },
                        )

            layer_pads = pads_by_layer.get(layer, [])
            if layer_pads:
                lp_geoms, p_tree = _layer_geoms_tree(layer, layer_pads, pad_layer_cache)

                def _track_pad_ok(ti: int, pi: int, ts=layer_traces, ps=layer_pads) -> bool:
                    return not are_same_assigned_net(ts[ti].trace.net, ps[pi].pad.net)

                for ti, pi, dist in _batch_clearance_pairs(
                    t_geoms,
                    windows,
                    p_tree,
                    lp_geoms,
                    max_track_clear_thresh - _EPS,
                    pair_filter=_track_pad_ok,
                ):
                    ta = layer_traces[ti]
                    p = layer_pads[pi]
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
                            nets=tuple(sorted({n for n in (ta.trace.net, p.pad.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, p.geom),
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
                            nets=tuple(sorted({n for n in (ta.trace.net, p.pad.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, p.geom),
                            metrics={
                                "clearance_mm": dist,
                                "threshold_mm": cfg["track_clear_warn_mm"],
                                "pair_kind": "track_pad",
                            },
                        )

            layer_vias = vias_by_layer.get(layer, [])
            if layer_vias:
                lv_geoms, v_tree = _layer_geoms_tree(layer, layer_vias, via_layer_cache)

                def _track_via_ok(ti: int, vi: int, ts=layer_traces, vs=layer_vias) -> bool:
                    return not are_same_assigned_net(ts[ti].trace.net, vs[vi].via.net)

                for ti, vi, dist in _batch_clearance_pairs(
                    t_geoms,
                    windows,
                    v_tree,
                    lv_geoms,
                    max_track_clear_thresh - _EPS,
                    pair_filter=_track_via_ok,
                ):
                    ta = layer_traces[ti]
                    v = layer_vias[vi]
                    if dist < cfg["track_clear_error_mm"] - _EPS:
                        report.error(
                            "TRACK_CLEAR",
                            (
                                f"Track ({ta.trace.net or 'unnetted'}) is {dist:.4f} mm "
                                f"from diff-net via on {layer} "
                                f"(< {cfg['track_clear_error_mm']:.4f} mm)."
                            ),
                            fix="Reroute track clear of the diff-net via.",
                            nets=tuple(sorted({n for n in (ta.trace.net, v.via.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, v.geom),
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
                            nets=tuple(sorted({n for n in (ta.trace.net, v.via.net) if n})),
                            layer=layer,
                            at_mm=_midpoint(ta.geom, v.geom),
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

        poly_margin = max(
            cfg["short_error_mm"],
            cfg["short_warn_mm"],
            cfg["pad_via_error_mm"],
            cfg["track_clear_error_mm"],
            cfg["track_clear_warn_mm"],
        ) + 1e-4

        for layer, lpolys in sorted(polys_by_layer.items()):
            p_geoms = np.asarray([cp.geom for cp in lpolys], dtype=object)
            shp.prepare(p_geoms)
            p_windows = clearance_windows(p_geoms, poly_margin)

            if len(lpolys) >= 2:
                cp_tree = STRtree(p_geoms)

                def _poly_poly_ok(i: int, j: int, rows=lpolys) -> bool:
                    return not are_same_assigned_net(rows[i].poly.net, rows[j].poly.net)

                for i, j, dist in _batch_clearance_pairs(
                    p_geoms,
                    p_windows,
                    cp_tree,
                    p_geoms,
                    cfg["short_error_mm"] - _EPS,
                    self_query=True,
                    pair_filter=_poly_poly_ok,
                    use_dwithin=True,
                ):
                    ca = lpolys[i]
                    cb = lpolys[j]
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

            lpads = pads_by_layer.get(layer, [])
            if lpads:
                lp_geoms, lp_tree = _layer_geoms_tree(layer, lpads, pad_layer_cache)

                def _poly_pad_ok(ci: int, pi: int, cps=lpolys, ps=lpads) -> bool:
                    return not are_same_assigned_net(cps[ci].poly.net, ps[pi].pad.net)

                for ci, pi, dist in _batch_clearance_pairs(
                    p_geoms,
                    p_windows,
                    lp_tree,
                    lp_geoms,
                    cfg["short_error_mm"] - _EPS,
                    pair_filter=_poly_pad_ok,
                    use_dwithin=True,
                ):
                    ca = lpolys[ci]
                    p = lpads[pi]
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

            lvias = vias_by_layer.get(layer, [])
            if lvias:
                lv_geoms, lv_tree = _layer_geoms_tree(layer, lvias, via_layer_cache)

                def _poly_via_ok(ci: int, vi: int, cps=lpolys, vs=lvias) -> bool:
                    return not are_same_assigned_net(cps[ci].poly.net, vs[vi].via.net)

                for ci, vi, dist in _batch_clearance_pairs(
                    p_geoms,
                    p_windows,
                    lv_tree,
                    lv_geoms,
                    cfg["pad_via_error_mm"] - _EPS,
                    pair_filter=_poly_via_ok,
                    use_dwithin=True,
                ):
                    ca = lpolys[ci]
                    v = lvias[vi]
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

            ltraces = traces_by_layer.get(layer, [])
            if ltraces:
                lt_geoms, lt_tree = _layer_geoms_tree(layer, ltraces, trace_layer_cache)

                def _poly_track_ok(ci: int, ti: int, cps=lpolys, ts=ltraces) -> bool:
                    return not are_same_assigned_net(cps[ci].poly.net, ts[ti].trace.net)

                for ci, ti, dist in _batch_clearance_pairs(
                    p_geoms,
                    p_windows,
                    lt_tree,
                    lt_geoms,
                    cfg["track_clear_error_mm"] - _EPS,
                    pair_filter=_poly_track_ok,
                    use_dwithin=True,
                ):
                    ca = lpolys[ci]
                    ta = ltraces[ti]
                    report.error(
                        "TRACK_CLEAR",
                        (
                            f"Copper polygon ({ca.poly.net or 'unnetted'}) is "
                            f"{dist:.4f} mm from diff-net track ({ta.trace.net or 'unnetted'}) "
                            f"on {layer} (< {cfg['track_clear_error_mm']:.4f} mm)."
                        ),
                        fix="Rebuild copper pour or clear polygon away from diff-net track.",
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
