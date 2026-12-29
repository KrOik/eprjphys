"""Terminal-independent 2.5D copper geometry, cell graph and distributed barrel stencils."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    FootprintGraphic,
    KeepoutRegion,
    Model3DBinding,
    NetClassSpec,
    NetInfo,
    Pad,
    PourRegion,
    SilkscreenText,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.net_classification import require_assigned_net
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.solvers.analytical import copper_resistivity, via_barrel_resistance_ohm
from eprjphys.solvers.cut_cell_2d import discretize_layer_cut_cells
from eprjphys.solvers.mesh_geometry import (
    WIDTH_SCALED_TRACE_CELLS,
    BoardGeometryIndex,
    CachedViaMeta,
    LayerCopperSpec,
    Point2D,
    ViaSpec,
    _CachedViaSegment,
    board_extent_mm,
    board_layer_z_positions_mm,
    coerce_layer_spec,
    coerce_via_spec,
    extract_polygonal,
    is_multilayer_pad,
    iter_geom_parts,
    pad_copper_layer,
    polygon_cell_areas,
    rasterize_board_copper_fill,
    rasterize_geometry,
    rasterize_part_boxes,
    rasterize_rects_and_disks_and_traces,
    rasterize_trace_supercover,
    repair_polygon_with_holes,
    resolve_layer_z_mm,
    sub_cell_copper_fraction,
    terminal_geometry,
    terminal_to_mask,
    to_polygon_geom,
    trace_to_polygon,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.raster_ops import (
    LayerSpatialIndex,
    geometry_map,
    geometry_stage,
    rasterize_layers_parallel,
    rasterize_small_parts,
    rasterize_traces_supercover_batch,
    small_parts,
)

from eprjphys.solvers.mesh_geometry import (
    _foil_graph as _foil_graph,
)
from eprjphys.solvers.mesh_geometry import (
    _union_and_cut_drills as _union_and_cut_drills,
)

# Compatibility shims for legacy private imports from mesh_25d.
_BoardGeometryIndex = BoardGeometryIndex
_CachedViaMeta = CachedViaMeta
_WIDTH_SCALED_TRACE_CELLS = WIDTH_SCALED_TRACE_CELLS
_board_extent_mm = board_extent_mm
_board_layer_z_positions_mm = board_layer_z_positions_mm
_coerce_layer_spec = coerce_layer_spec
_coerce_via_spec = coerce_via_spec
_extract_polygonal = extract_polygonal
_is_multilayer_pad = is_multilayer_pad
_iter_geom_parts = iter_geom_parts
_pad_copper_layer = pad_copper_layer
_polygon_cell_areas = polygon_cell_areas
_rasterize_board_copper_fill = rasterize_board_copper_fill
_rasterize_geometry = rasterize_geometry
_rasterize_part_boxes = rasterize_part_boxes
_rasterize_rects_and_disks_and_traces = rasterize_rects_and_disks_and_traces
_rasterize_trace_supercover = rasterize_trace_supercover
_repair_polygon_with_holes = repair_polygon_with_holes
_resolve_layer_z_mm = resolve_layer_z_mm
_sub_cell_copper_fraction = sub_cell_copper_fraction
_terminal_geometry = terminal_geometry
_terminal_to_mask = terminal_to_mask
_to_polygon_geom = to_polygon_geom
_trace_to_polygon = trace_to_polygon


# (layer, row, col) -> ((node_id, piece_polygon, area_mm2), ...) for every cut cell.
CutCellPieces = Mapping[tuple[int, int, int], tuple[tuple[int, Polygon, float], ...]]


class GridLimitError(ValueError):
    """Grid rejected before allocation. Keep the cell count available to callers."""

    required_grid_cells: int

    @classmethod
    def for_shape(cls, layers: int, ny: int, nx: int, limit: int, pitch: float | None = None):
        count = layers * ny * nx
        msg = f"Grid size {layers}x{ny}x{nx}={count} exceeds max_grid_cells={limit}."
        if pitch is not None:
            suggested = pitch * math.sqrt(count / float(limit))
            msg += (
                f" Increase dx_mm/dy_mm (suggested >= {suggested:.3f} mm) or set auto_coarsen=True."
            )
        exc = cls(msg)
        exc.required_grid_cells = count
        return exc


@dataclass(frozen=True, slots=True)
class NodeSet:
    """Terminal region given directly as copper node ids of one layer."""

    nodes: tuple[int, ...]













class ViaClearances:
    """Foreign via antipads for one layer, reusable across all rails."""

    def __init__(self, vias, clearance_mm):
        self.points = shapely.points([(v.x_mm, v.y_mm) for v in vias]) if vias else None
        self.radii = np.array([max(v.drill_mm, v.pad_mm) * 0.5 + clearance_mm for v in vias])
        self.nets = np.array([v.net for v in vias], dtype=object)

    def subtract(self, plane, net, *, quad_segs):
        # Distance to the disk center is a conservative rejection test.
        # Preserve the original polygon resolution for every candidate.
        if self.points is None or plane.is_empty:
            return plane
        shapely.prepare(plane)
        near = (self.nets != net) & shapely.dwithin(plane, self.points, self.radii)
        if not near.any():
            return plane
        holes = shapely.buffer(self.points[near], self.radii[near], quad_segs=quad_segs)
        return plane.difference(unary_union(holes))


















# Traces narrower than this many grid cells get width-true conductance scaling; wider traces
# rasterize to >= 4 rows, where the +-1 row discretization error is already small.


def _trace_width_mm(item: Any) -> float | None:
    if isinstance(item, TraceSegment):
        return float(item.width_mm)
    if isinstance(item, tuple) and len(item) == 3:
        try:
            return float(item[2])
        except (TypeError, ValueError):
            return None
    return None


def _trace_endpoints(item: Any) -> tuple[Point2D, Point2D] | None:
    if isinstance(item, TraceSegment):
        return item.start_mm, item.end_mm
    if isinstance(item, tuple) and len(item) == 3:
        try:
            p0 = (float(item[0][0]), float(item[0][1]))
            p1 = (float(item[1][0]), float(item[1][1]))
        except (TypeError, ValueError, IndexError):
            return None
        return p0, p1
    return None












@dataclass(slots=True)
class _LayerGeometry:
    copper: BaseGeometry
    antipads: BaseGeometry
    polygons: np.ndarray
    narrow: Any
    wide: list[BaseGeometry]
    bounds: tuple[float, float, float, float] | None = None
    rects: np.ndarray | None = None
    disks: np.ndarray | None = None
    round_traces: np.ndarray | None = None


def _distinct_layer_map(fn, groups, key, *, parallel):
    """Compute read-only results once per distinct input in this grid snapshot."""
    unique = []
    positions = {}
    order = []
    for group in groups:
        slot = positions.setdefault(key(group), len(unique))
        if slot == len(unique):
            unique.append(group)
        order.append(slot)
    del positions  # Release potentially large WKB keys before meshing.
    results = geometry_map(fn, unique, parallel=parallel)
    return [results[i] for i in order]


def _void_key(group):
    # Through drills share objects across layers. All operands stay live in
    # the caller; preserve order and multiplicity, including blind/buried vias.
    return tuple(map(id, group))


def _antipad_union(items):
    check_solver_cancelled()
    voids = [g for g in map(_to_polygon_geom, items) if not g.is_empty]
    return _extract_polygonal(unary_union(voids)) if voids else Polygon()


def _prepare_layer(
    spec: LayerCopperSpec,
    narrow_limit: float,
    cap_style: str,
    *,
    need_union: bool = True,
    antipads: BaseGeometry | None = None,
) -> _LayerGeometry:
    """Build copper using the optional read-only antipad union from this snapshot."""
    if not need_union and not spec.antipads and cap_style == "round":
        # Lattice fast path: avoid expensive GEOS unary_union of hundreds of via disks,
        # rectangular pads, and hatched traces when antipads are absent.
        general_polys: list[BaseGeometry] = []
        rect_list: list[tuple[float, float, float, float]] = []
        disk_list: list[tuple[float, float, float]] = []
        for item in spec.polygons:
            if (
                isinstance(item, tuple)
                and len(item) == 4
                and all(isinstance(v, (int, float)) for v in item)
            ):
                cx, cy, w, h = (float(v) for v in item)
                if w > 0.0 and h > 0.0:
                    rect_list.append((cx, cy, w, h))
            elif (
                isinstance(item, tuple)
                and len(item) == 3
                and all(isinstance(v, (int, float)) for v in item)
            ):
                cx, cy, rad = (float(v) for v in item)
                if rad > 0.0:
                    disk_list.append((cx, cy, rad))
            else:
                g = _to_polygon_geom(item)
                if not g.is_empty:
                    general_polys.append(g)

        trace_rows: list[tuple[float, float, float, float, float]] = []
        for t in spec.traces:
            ep = _trace_endpoints(t)
            w = _trace_width_mm(t) or 0.0
            if ep is not None and w > 0.0:
                (x0, y0), (x1, y1) = ep
                if x0 == x1 and y0 == y1:
                    disk_list.append((x0, y0, 0.5 * w))
                else:
                    trace_rows.append((x0, y0, x1, y1, w))
            else:
                g = _trace_to_polygon(t, cap_style)
                if not g.is_empty:
                    general_polys.append(g)

        copper = (
            _extract_polygonal(unary_union(general_polys))
            if len(general_polys) > 1
            else (general_polys[0] if general_polys else Polygon())
        )
        rects = np.asarray(rect_list, dtype=np.float64) if rect_list else None
        disks = np.asarray(disk_list, dtype=np.float64) if disk_list else None
        round_traces = np.asarray(trace_rows, dtype=np.float64) if trace_rows else None

        b_xmin = math.inf
        b_ymin = math.inf
        b_xmax = -math.inf
        b_ymax = -math.inf
        if not copper.is_empty:
            gx0, gy0, gx1, gy1 = copper.bounds
            b_xmin, b_ymin, b_xmax, b_ymax = gx0, gy0, gx1, gy1
        if rects is not None:
            b_xmin = min(b_xmin, float(np.min(rects[:, 0] - 0.5 * rects[:, 2])))
            b_xmax = max(b_xmax, float(np.max(rects[:, 0] + 0.5 * rects[:, 2])))
            b_ymin = min(b_ymin, float(np.min(rects[:, 1] - 0.5 * rects[:, 3])))
            b_ymax = max(b_ymax, float(np.max(rects[:, 1] + 0.5 * rects[:, 3])))
        if disks is not None:
            b_xmin = min(b_xmin, float(np.min(disks[:, 0] - disks[:, 2])))
            b_xmax = max(b_xmax, float(np.max(disks[:, 0] + disks[:, 2])))
            b_ymin = min(b_ymin, float(np.min(disks[:, 1] - disks[:, 2])))
            b_ymax = max(b_ymax, float(np.max(disks[:, 1] + disks[:, 2])))
        if round_traces is not None:
            tr_r = 0.5 * round_traces[:, 4]
            tx_lo = np.minimum(round_traces[:, 0], round_traces[:, 2]) - tr_r
            tx_hi = np.maximum(round_traces[:, 0], round_traces[:, 2]) + tr_r
            ty_lo = np.minimum(round_traces[:, 1], round_traces[:, 3]) - tr_r
            ty_hi = np.maximum(round_traces[:, 1], round_traces[:, 3]) + tr_r
            b_xmin = min(b_xmin, float(np.min(tx_lo)))
            b_xmax = max(b_xmax, float(np.max(tx_hi)))
            b_ymin = min(b_ymin, float(np.min(ty_lo)))
            b_ymax = max(b_ymax, float(np.max(ty_hi)))
        layer_bounds = (b_xmin, b_ymin, b_xmax, b_ymax) if math.isfinite(b_xmin) else None

        narrow_segs: Any = ()
        wide: list[BaseGeometry] = []
        if round_traces is not None:
            is_narrow = round_traces[:, 4] < narrow_limit
            if np.any(is_narrow):
                narrow_segs = round_traces[is_narrow]
                wide = list(general_polys)
                if rects is not None:
                    wide.extend(
                        shapely.box(
                            rects[:, 0] - 0.5 * rects[:, 2],
                            rects[:, 1] - 0.5 * rects[:, 3],
                            rects[:, 0] + 0.5 * rects[:, 2],
                            rects[:, 1] + 0.5 * rects[:, 3],
                        )
                    )
                if disks is not None:
                    wide.extend(
                        shapely.buffer(
                            shapely.points(disks[:, 0], disks[:, 1]), disks[:, 2], quad_segs=16
                        )
                    )
                wide_tr = round_traces[~is_narrow]
                if len(wide_tr):
                    w_lines = shapely.linestrings(
                        np.stack((wide_tr[:, :2], wide_tr[:, 2:4]), axis=1)
                    )
                    wide.extend(
                        shapely.buffer(
                            w_lines, 0.5 * wide_tr[:, 4], quad_segs=16, cap_style="round"
                        )
                    )

        return _LayerGeometry(
            copper,
            Polygon(),
            np.asarray(general_polys, dtype=object),
            narrow_segs,
            wide,
            bounds=layer_bounds,
            rects=rects,
            disks=disks,
            round_traces=round_traces,
        )

    polys = [g for g in map(_to_polygon_geom, spec.polygons) if not g.is_empty]
    parts = polys.copy()
    wide = polys.copy()
    narrow = []
    if spec.traces:
        # Standard TraceSegments and triples share a vectorized line-buffer pass.
        # Keep the original input order for the union and the width correction.
        ends = [_trace_endpoints(t) for t in spec.traces]
        width = np.asarray([_trace_width_mm(t) or 0 for t in spec.traces], dtype=float)
        regular = np.asarray([e is not None for e in ends]) & (width > 0)
        outlines = np.full(len(ends), None, dtype=object)
        lines = np.full(len(ends), None, dtype=object)
        if regular.any():
            lines[regular] = shapely.linestrings(
                [e for e, ok in zip(ends, regular, strict=True) if ok]
            )
            zero = regular & (shapely.length(lines) == 0)
            nonzero = regular & ~zero
            outlines[nonzero] = shapely.buffer(
                lines[nonzero], width[nonzero] / 2, quad_segs=16, cap_style=cap_style
            )
            outlines[zero] = shapely.buffer(
                shapely.get_point(lines[zero], 0), width[zero] / 2, quad_segs=12
            )
        for i in np.flatnonzero(~regular):
            outlines[i] = _trace_to_polygon(spec.traces[i], cap_style)
        live = ~shapely.is_empty(outlines)
        scaled = live & regular & (width < narrow_limit)
        parts.extend(outlines[live])
        wide.extend(outlines[live & ~scaled])
        for i in np.flatnonzero(scaled):
            (x0, y0), (x1, y1) = ends[i]
            narrow.append((outlines[i], lines[i], abs(x1 - x0), abs(y1 - y0), width[i]))
    copper = _extract_polygonal(unary_union(parts)) if parts else Polygon()
    if antipads is None:
        antipads = _antipad_union(spec.antipads)
    if not antipads.is_empty and not copper.is_empty:
        copper = _extract_polygonal(copper.difference(antipads))
    return _LayerGeometry(
        copper,
        antipads,
        np.asarray(polys, dtype=object),
        narrow,
        wide,
        bounds=None if copper.is_empty else copper.bounds,
    )


def _recover_layer_features(
    spec: LayerCopperSpec,
    layer: _LayerGeometry,
    mask: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
    ap_mask: np.ndarray | None,
) -> None:
    """Restore thin features hidden by a union, respecting physical antipad cuts."""
    if layer.rects is not None or layer.disks is not None or layer.round_traces is not None:
        _rasterize_rects_and_disks_and_traces(
            layer.rects, layer.disks, layer.round_traces, mask, x, y, dx, dy
        )
    small = small_parts(layer.polygons, dx, dy)
    index = None
    if not layer.antipads.is_empty:
        index = LayerSpatialIndex(shapely.get_parts(layer.antipads))
        if len(small):
            small = index.subtract_polygon_parts(small)
            small = small[~shapely.is_empty(small)]
    rasterize_small_parts(small, mask, x, y, dx, dy)
    rasterize_traces_supercover_batch(
        spec.traces, mask, x, y, dx, dy, antipads=index, antipad_mask=ap_mask
    )




























def build_board_layer_specs(
    board: BoardGeometry,
    net: str,
    *,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    clip_bounds_mm: tuple[float, float, float, float] | None = None,
    _index: _BoardGeometryIndex | None = None,
) -> tuple[list[LayerCopperSpec], list[Via]]:
    """Construct `LayerCopperSpec`s and `Via` list for *net* on *board*.

    Handles Multi-Layer (THT) pads by placing their pad copper on outer layers
    and adding a plated barrel via if one does not already exist at that pad.
    Optional *clip_bounds_mm* pre-filters geometry for fast local ROI extraction.
    """
    require_assigned_net(net)
    copper_layers = board.copper_layers()
    if not copper_layers:
        raise ValueError("BoardGeometry has no copper layers in stackup.")

    z_map = _board_layer_z_positions_mm(
        board, default_board_thickness_mm=default_board_thickness_mm
    )
    layer_idx_map = {layer.name: i for i, layer in enumerate(copper_layers)}
    n_layers = len(copper_layers)
    top_name = copper_layers[0].name
    bot_name = copper_layers[-1].name

    clip_box: BaseGeometry | None = None
    c_xmin = c_ymin = c_xmax = c_ymax = 0.0
    if clip_bounds_mm is not None:
        c_xmin, c_ymin, c_xmax, c_ymax = (float(v) for v in clip_bounds_mm)
        pad_margin = max(2.0, 0.1 * max(c_xmax - c_xmin, c_ymax - c_ymin))
        clip_box = box(
            c_xmin - pad_margin,
            c_ymin - pad_margin,
            c_xmax + pad_margin,
            c_ymax + pad_margin,
        )

    index = _index or _BoardGeometryIndex(
        board, antipad_clearance_mm, index_vias=subtract_foreign_via_antipads
    )
    net_vias = list(index.vias.get(net, ()))
    net_pads = index.pads.get(net, ())

    # Synthesize through-hole barrels for Multi-Layer pads on this net if missing.
    multilayer_pads = [pad for pad in net_pads if _is_multilayer_pad(pad, layer_idx_map)]
    if n_layers >= 2 and multilayer_pads:
        # This index is incremental: an earlier THT pad may have synthesized
        # a barrel that a later pad must reuse. Test the original open square
        # tolerance after candidate lookup, including adjacent bins.
        tol = 0.05
        buckets: dict[tuple[int, int], list[Point2D]] = {}

        def bucket(x: float, y: float) -> tuple[int, int]:
            return math.floor(x / tol), math.floor(y / tol)

        for via in net_vias:
            buckets.setdefault(bucket(via.x_mm, via.y_mm), []).append((via.x_mm, via.y_mm))
        for pad in multilayer_pads:
            x, y = pad.x_mm, pad.y_mm
            i, j = bucket(x, y)
            if any(
                abs(x - vx) < tol and abs(y - vy) < tol
                for u in (i - 1, i, i + 1)
                for v in (j - 1, j, j + 1)
                for vx, vy in buckets.get((u, v), ())
            ):
                continue
            drill = (
                pad.drill_mm if pad.drill_mm > 0.0
                else max(0.3, 0.5 * min(pad.width_mm, pad.height_mm))
            )
            net_vias.append(
                Via(
                    net=net,
                    x_mm=x,
                    y_mm=y,
                    drill_mm=drill,
                    pad_mm=max(drill + 0.2, min(pad.width_mm, pad.height_mm)),
                    start_layer=top_name,
                    end_layer=bot_name,
                    is_tht_pad=True,
                )
            )
            buckets.setdefault((i, j), []).append((x, y))

    if clip_bounds_mm is not None:
        v_margin = 2.0
        net_vias = [
            v
            for v in net_vias
            if (c_xmin - v_margin <= v.x_mm <= c_xmax + v_margin)
            and (c_ymin - v_margin <= v.y_mm <= c_ymax + v_margin)
        ]

    def layer_spec(l_i: int) -> LayerCopperSpec:
        layer = copper_layers[l_i]
        raw_pours = index.pours.get((net, layer.name), ())
        polys: list[Any] = []
        if subtract_foreign_via_antipads and raw_pours:
            pour_geoms = [index.polygon(p) for p in raw_pours]
            if clip_box is not None:
                pour_geoms = [
                    _extract_polygonal(g.intersection(clip_box))
                    for g in pour_geoms
                    if not g.is_empty and g.intersects(clip_box)
                ]
            pour_geoms = [g for g in pour_geoms if not g.is_empty]
            if pour_geoms:
                merged_pour = _extract_polygonal(unary_union(pour_geoms))
                merged_pour = index.cut_foreign_vias(merged_pour, net, l_i)
                if not merged_pour.is_empty:
                    polys.append(merged_pour)
        elif raw_pours:
            if clip_box is not None:
                for p in raw_pours:
                    g = index.polygon(p)
                    if not g.is_empty and g.intersects(clip_box):
                        clipped = _extract_polygonal(g.intersection(clip_box))
                        if not clipped.is_empty:
                            polys.append(clipped)
            else:
                polys.extend(raw_pours)

        traces: list[TraceSegment] = []
        for t in index.traces.get((net, layer.name), ()):
            if clip_bounds_mm is not None:
                tm = max(t.width_mm, 1.0)
                tx0, ty0 = t.start_mm
                tx1, ty1 = t.end_mm
                if (
                    max(tx0, tx1) < c_xmin - tm
                    or min(tx0, tx1) > c_xmax + tm
                    or max(ty0, ty1) < c_ymin - tm
                    or min(ty0, ty1) > c_ymax + tm
                ):
                    continue
            traces.append(t)

        tht_pad_geoms_on_layer: list[BaseGeometry] = []
        for pad in net_pads:
            is_multi = _is_multilayer_pad(pad, layer_idx_map)
            on_this_layer = pad.layer == layer.name or (
                is_multi and l_i in (0, n_layers - 1)
            )
            if not on_this_layer and pad.copper_polygons:
                on_this_layer = any(cp.layer == layer.name for cp in pad.copper_polygons)
            if not on_this_layer:
                continue
            if clip_bounds_mm is not None:
                pm = max(pad.width_mm, pad.height_mm, 1.0)
                if not (
                    c_xmin - pm <= pad.x_mm <= c_xmax + pm
                    and c_ymin - pm <= pad.y_mm <= c_ymax + pm
                ):
                    continue
            if pad.copper_polygons:
                has_explicit_layers = any(cp.layer in layer_idx_map for cp in pad.copper_polygons)
                for cp in pad.copper_polygons:
                    if has_explicit_layers and cp.layer in layer_idx_map and cp.layer != layer.name:
                        continue
                    g = index.polygon(cp)
                    polys.append(g)
                    if is_multi or pad.drill_mm > 0.0:
                        tht_pad_geoms_on_layer.append(g)
            else:
                rect_spec = (pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm)
                polys.append(rect_spec)
                if is_multi or pad.drill_mm > 0.0:
                    tht_pad_geoms_on_layer.append(_to_polygon_geom(rect_spec))

        for via in net_vias:
            if via.start_layer in layer_idx_map and via.end_layer in layer_idx_map:
                lo = min(layer_idx_map[via.start_layer], layer_idx_map[via.end_layer])
                hi = max(layer_idx_map[via.start_layer], layer_idx_map[via.end_layer])
                if l_i in (lo, hi) and via.pad_mm > 0.0:
                    if via.is_tht_pad and tht_pad_geoms_on_layer:
                        via_pt = Point(via.x_mm, via.y_mm)
                        via_tol = max(0.5 * via.drill_mm, 0.05)
                        if any(g.distance(via_pt) <= via_tol for g in tht_pad_geoms_on_layer):
                            continue
                    polys.append((via.x_mm, via.y_mm, 0.5 * via.pad_mm))

        return LayerCopperSpec(
            name=layer.name,
            thickness_m=layer.thickness_m,
            tcr_per_c=layer.tcr_per_c,
            polygons=polys,
            traces=traces,
            antipads=(),
            z_mm=z_map.get(layer.name),
        )

    # Via envelopes and source polygons are read-only. Each worker owns its
    # merged pour, so even expensive boolean cuts are independent by layer.
    count = sum(len(index.pours.get((net, layer.name), ())) for layer in copper_layers)
    work = count + (len(board.vias) if count and subtract_foreign_via_antipads else 0)
    return geometry_map(layer_spec, range(n_layers), parallel=work >= 64), net_vias








class EmptyCopperError(ValueError):
    """No copper intersects this domain."""


def via_stencils(
    via_specs: Sequence[ViaSpec],
    layer_names: tuple[str, ...],
    layer_z_mm: tuple[float, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    copper_mask: np.ndarray,
    cell_id: np.ndarray,
    *,
    pieces: CutCellPieces | None = None,
) -> tuple[np.ndarray, np.ndarray, tuple[_CachedViaMeta, ...]]:
    """Project barrels only onto copper that intersects their physical footprints.

    With cut-cell *pieces*, a barrel binds in a cut cell only to the copper piece its disk
    overlaps most, never to another piece across an insulating moat in the same cell.
    """
    layer_index = {name: i for i, name in enumerate(layer_names)}
    _, ny, nx = copper_mask.shape
    via_u_list: list[int] = []
    via_v_list: list[int] = []
    via_meta: list[_CachedViaMeta] = []
    x0_grid = float(x_coords_mm[0]) if nx else 0.0
    y0_grid = float(y_coords_mm[0]) if ny else 0.0

    for via in via_specs:
        if via.start_layer not in layer_index or via.end_layer not in layer_index:
            raise ValueError(
                f"Via {via.via_id!r} references unknown layer "
                f"({via.start_layer!r} -> {via.end_layer!r})."
            )
        i_start = layer_index[via.start_layer]
        i_end = layer_index[via.end_layer]
        i_lo, i_hi = (i_start, i_end) if i_start <= i_end else (i_end, i_start)
        direction_sign = 1.0 if i_start <= i_end else -1.0

        radius_mm = max(0.5 * via.pad_mm, 0.5 * via.drill_mm, 0.0)
        c_center = min(max(int(math.floor((via.x_mm - x0_grid) / dx_mm + 0.5)), 0), nx - 1)
        r_center = min(max(int(math.floor((via.y_mm - y0_grid) / dy_mm + 0.5)), 0), ny - 1)

        c_rad = int(math.ceil((radius_mm + 0.5 * dx_mm) / dx_mm))
        r_rad = int(math.ceil((radius_mm + 0.5 * dy_mm) / dy_mm))
        c0 = max(0, c_center - c_rad)
        c1 = min(nx, c_center + c_rad + 1)
        r0 = max(0, r_center - r_rad)
        r1 = min(ny, r_center + r_rad + 1)
        cand_cells: list[tuple[int, int]] = []
        rad_sq = radius_mm * radius_mm + 1.0e-12
        for rr in range(r0, r1):
            dy_box = max(abs(float(y_coords_mm[rr] - via.y_mm)) - 0.5 * dy_mm, 0.0)
            for cc in range(c0, c1):
                dx_box = max(abs(float(x_coords_mm[cc] - via.x_mm)) - 0.5 * dx_mm, 0.0)
                if (dx_box * dx_box + dy_box * dy_box) <= rad_sq:
                    cand_cells.append((rr, cc))

        layer_cells: dict[int, list[tuple[int, int]]] = {}
        node_at: dict[tuple[int, int, int], int] = {}
        disk: BaseGeometry | None = None
        for l_idx in range(i_lo, i_hi + 1):
            hits = []
            for rr, cc in cand_cells:
                if not copper_mask[l_idx, rr, cc]:
                    continue
                options = pieces.get((l_idx, rr, cc)) if pieces else None
                if options:
                    if disk is None:
                        center = Point(via.x_mm, via.y_mm)
                        disk = center.buffer(radius_mm, 16) if radius_mm > 0.0 else center
                    best, best_area = -1, -1.0
                    for node, poly, _ in options:
                        if disk.area > 0.0:
                            ov = poly.intersection(disk).area
                            if ov <= 0.0:
                                continue
                        elif poly.distance(disk) > 1.0e-9:
                            continue
                        else:
                            ov = 0.0
                        if ov > best_area:
                            best, best_area = int(node), ov
                    if best < 0:
                        continue
                    node_at[(l_idx, rr, cc)] = best
                else:
                    node_at[(l_idx, rr, cc)] = int(cell_id[l_idx, rr, cc])
                hits.append((rr, cc))
            if hits:
                layer_cells[l_idx] = hits

        connected_layers = sorted(layer_cells.keys())
        total_span_mm = abs(layer_z_mm[i_hi] - layer_z_mm[i_lo])
        total_barrel_m = (
            float(via.barrel_length_m)
            if via.barrel_length_m is not None
            else max(mm_to_m(total_span_mm), 1.0e-6)
        )
        r_nom_20c = via_barrel_resistance_ohm(
            drill_diam_m=mm_to_m(via.drill_mm),
            plating_thickness_m=via.plating_m,
            barrel_length_m=total_barrel_m,
            temp_c=20.0,
        )

        if via.fill_sigma_s_per_m:
            area = math.pi * max(0, mm_to_m(via.drill_mm) / 2 - via.plating_m) ** 2
            r_nom_20c = 1 / (1 / r_nom_20c + via.fill_sigma_s_per_m * area / total_barrel_m)
        segments_info: list[_CachedViaSegment] = []
        if len(connected_layers) >= 2:
            for l_a, l_b in zip(connected_layers[:-1], connected_layers[1:], strict=True):
                if via.barrel_length_m is not None and total_span_mm > 0.0:
                    frac = abs(layer_z_mm[l_b] - layer_z_mm[l_a]) / total_span_mm
                    seg_len_m = max(float(via.barrel_length_m) * frac, 1.0e-6)
                elif via.barrel_length_m is not None:
                    seg_len_m = float(via.barrel_length_m) / float(len(connected_layers) - 1)
                else:
                    seg_len_m = max(mm_to_m(abs(layer_z_mm[l_b] - layer_z_mm[l_a])), 1.0e-6)

                common = sorted(set(layer_cells[l_a]) & set(layer_cells[l_b]))
                if common:
                    pairs = [(rc, rc) for rc in common]
                else:
                    best_pair = min(
                        ((ca, cb) for ca in layer_cells[l_a] for cb in layer_cells[l_b]),
                        key=lambda p: (
                            (x_coords_mm[p[0][1]] - x_coords_mm[p[1][1]]) ** 2
                            + (y_coords_mm[p[0][0]] - y_coords_mm[p[1][0]]) ** 2
                        ),
                    )
                    pairs = [best_pair]

                r_seg_20c = via_barrel_resistance_ohm(
                    drill_diam_m=mm_to_m(via.drill_mm),
                    plating_thickness_m=via.plating_m,
                    barrel_length_m=seg_len_m,
                    temp_c=20.0,
                )
                if via.fill_sigma_s_per_m:
                    r_seg_20c = r_nom_20c * seg_len_m / total_barrel_m
                edge_start = len(via_u_list)
                seg_u_list: list[int] = []
                seg_v_list: list[int] = []
                for ca, cb in pairs:
                    u_c = node_at[(l_a, ca[0], ca[1])]
                    v_c = node_at[(l_b, cb[0], cb[1])]
                    via_u_list.append(u_c)
                    via_v_list.append(v_c)
                    seg_u_list.append(u_c)
                    seg_v_list.append(v_c)
                edge_end = len(via_u_list)

                segments_info.append(
                    _CachedViaSegment(
                        l_a=l_a,
                        l_b=l_b,
                        seg_len_m=seg_len_m,
                        r_seg_20c=r_seg_20c,
                        edge_start=edge_start,
                        edge_end=edge_end,
                        u_cells=np.array(seg_u_list, dtype=np.int64),
                        v_cells=np.array(seg_v_list, dtype=np.int64),
                        traversed_layers=tuple(range(min(l_a, l_b), max(l_a, l_b) + 1)),
                    )
                )

        via_meta.append(
            _CachedViaMeta(
                via=via,
                direction_sign=direction_sign,
                total_barrel_m=total_barrel_m,
                r_nom_20c=r_nom_20c,
                segments=tuple(segments_info),
            )
        )

    u_via = np.array(via_u_list, dtype=np.int64)
    v_via = np.array(via_v_list, dtype=np.int64)

    for item in via_meta:
        for seg in item.segments:
            seg.u_cells.setflags(write=False)
            seg.v_cells.setflags(write=False)
    return u_via, v_via, tuple(via_meta)


def _fit_grid(bounds, dx, dy, layers, limit, auto_coarsen, origin):
    """Snap from the original envelope at each pitch. Never grow a previous crop."""
    left, bottom, right, top = bounds
    minimum = layers
    if origin is not None:
        x0, y0 = origin
        # Crossing a fixed vertex requires at least two cells along that axis.
        minimum *= (1 + (left < x0 < right)) * (1 + (bottom < y0 < top))
    while True:
        x, y = left, bottom
        if origin is not None:
            x = x0 + math.floor((left - x0) / dx + 1e-9) * dx
            y = y0 + math.floor((bottom - y0) / dy + 1e-9) * dy
        nx = max(1, math.ceil((right - x) / dx - 1e-9))
        ny = max(1, math.ceil((top - y) / dy - 1e-9))
        size = layers * ny * nx
        if size <= limit:
            return x, y, nx, ny, dx, dy
        if not auto_coarsen:
            raise GridLimitError.for_shape(layers, ny, nx, limit, dx)
        if minimum > limit:
            raise ValueError(f"At least {minimum} cells are required across this grid origin.")
        scale = math.sqrt(size / float(limit)) * 1.02
        dx, dy = float(dx * scale), float(dy * scale)


@dataclass(frozen=True, slots=True, eq=False)
class CopperMesh:
    """One net on a cell-centred lattice. Terminals and physics do not own connectivity.

    Nodes ``0 .. n_cells - 1`` follow ``copper_mask`` in raster order. With cut cells each
    copper cell's node is its largest copper piece. Further disconnected pieces of split
    cells are appended as extra physical nodes carrying their cell's ``copper_coords``.

    ``u_x/u_y`` (+ ``geom_*``) is a positive lattice-aligned view of the in-plane
    conductance used by inductive/legacy consumers. ``dc_*`` is the exact DC operator:
    ``g = sigma * dc_geom`` with harmonic sigma for unowned faces (``dc_owner < 0``) and
    the owning piece's sigma for condensed cut-cell branches, which may be negative.
    """

    layer_names: tuple[str, ...]
    thicknesses_m: np.ndarray
    layer_z_mm: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    copper_mask: np.ndarray
    copper_coords: np.ndarray
    cell_id: np.ndarray
    u_x: np.ndarray
    v_x: np.ndarray
    geom_x: np.ndarray
    u_y: np.ndarray
    v_y: np.ndarray
    geom_y: np.ndarray
    u_via: np.ndarray
    v_via: np.ndarray
    via_meta: tuple[_CachedViaMeta, ...]
    n_comp: int
    labels: np.ndarray
    conductance_scale: np.ndarray | None
    tcr: tuple[float, ...] = ()
    dc_u: np.ndarray | None = None
    dc_v: np.ndarray | None = None
    dc_geom: np.ndarray | None = None
    dc_owner: np.ndarray | None = None
    node_area_mm2: np.ndarray | None = None
    cut_cells: CutCellPieces = field(default_factory=dict)
    open_x_lo_mm: np.ndarray | None = None
    open_y_lo_mm: np.ndarray | None = None

    # Per-solve, private mesh view: do not mutate a shared discretization.
    # Rows index copper pieces, not raster cells (several may occupy a cell).
    piece_temperature_c: tuple[np.ndarray, np.ndarray] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def n_nodes(self) -> int:
        return len(self.copper_coords)

    @property
    def has_cut_cells(self) -> bool:
        return bool(self.cut_cells)

    @property
    def split_cells(self) -> dict[tuple[int, int, int], tuple[tuple[int, Polygon, float], ...]]:
        """Cells holding two or more disconnected copper pieces."""
        return {key: val for key, val in self.cut_cells.items() if len(val) >= 2}

    def node_values(self, field_3d: np.ndarray) -> np.ndarray:
        """Gather a ``(n_layers, ny, nx)`` field at every node, extra pieces included."""
        coords = self.copper_coords
        return np.asarray(field_3d)[coords[:, 0], coords[:, 1], coords[:, 2]]

    def inplane_operator(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if self.dc_u is not None:
            return self.dc_u, self.dc_v, self.dc_geom, self.dc_owner  # type: ignore[return-value]
        u = np.concatenate((self.u_x, self.u_y))
        return (
            u,
            np.concatenate((self.v_x, self.v_y)),
            np.concatenate((self.geom_x, self.geom_y)),
            np.full(len(u), -1, dtype=np.int64),
        )

    @classmethod
    def from_specs(
        cls,
        layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
        vias: Sequence[ViaSpec | Via] = (),
        *,
        dx_mm: float = 0.5,
        dy_mm: float = 0.5,
        bounds_mm: tuple[float, float, float, float] | None = None,
        default_board_thickness_mm: float = 1.6,
        max_grid_cells: int = 500_000,
        auto_coarsen: bool = False,
        trace_cap_style: str = "round",
        use_cut_cells: bool = False,
        grid_origin_mm: tuple[float, float] | None = None,
    ) -> CopperMesh:
        """Build the copper graph.

        ``use_cut_cells`` clips polygon/trace copper against every cell and gives each
        disconnected sub-cell piece its own node with a mimetic face operator. Direct
        ``copper_mask`` inputs carry no sub-cell geometry and always use the lattice.
        For comparisons, ``grid_origin_mm`` defines a common grid vertex.
        The mesh covers just the net, snapped outwards to this lattice. Moving an
        unrelated copper island cannot change the phase at the same effective pitch.
        """
        if not layers:
            raise ValueError("At least one copper layer is required.")
        if not all(math.isfinite(x) and x > 0 for x in (dx_mm, dy_mm)):
            raise ValueError("Grid spacing dx_mm and dy_mm must be positive and finite.")
        if max_grid_cells < len(layers):
            raise ValueError("max_grid_cells must allow at least one cell per layer.")
        if bounds_mm is not None and not all(map(math.isfinite, bounds_mm)):
            raise ValueError("Grid bounds must be finite.")

        layer_specs = [_coerce_layer_spec(spec) for spec in layers]
        layer_names = tuple(spec.name for spec in layer_specs)
        if len(set(layer_names)) != len(layer_names):
            raise ValueError("Copper layer names must be unique.")
        n_layers = len(layer_specs)

        for spec in layer_specs:
            if spec.thickness_m <= 0.0:
                raise ValueError(f"Layer {spec.name!r} thickness_m must be positive.")

        layer_z_mm = _resolve_layer_z_mm(layer_specs, default_board_thickness_mm)
        via_specs = [_coerce_via_spec(v, i) for i, v in enumerate(vias)]

        has_direct_masks = all(spec.copper_mask is not None for spec in layer_specs)
        if grid_origin_mm is not None:
            if has_direct_masks or bounds_mm is not None:
                raise ValueError("grid_origin_mm requires geometry and automatic bounds.")
            if (
                not isinstance(grid_origin_mm, (tuple, list))
                or len(grid_origin_mm) != 2
                or any(
                    isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                    for v in grid_origin_mm
                )
            ):
                raise ValueError("grid_origin_mm must have two finite coordinates.")
        if not has_direct_masks and any(sp.copper_mask is not None for sp in layer_specs):
            raise ValueError("Provide copper_mask on every layer or use geometry throughout.")
        if not has_direct_masks:
            narrow_limit = _WIDTH_SCALED_TRACE_CELLS * min(dx_mm, dy_mm)
            n_parts = sum(len(s.polygons) + len(s.traces) + len(s.antipads) for s in layer_specs)
            voids = _distinct_layer_map(
                _antipad_union, [s.antipads for s in layer_specs], _void_key, parallel=n_parts >= 64
            )
            prepared = geometry_map(
                lambda i: _prepare_layer(
                    layer_specs[i],
                    narrow_limit,
                    trace_cap_style,
                    need_union=bool(use_cut_cells),
                    antipads=voids[i],
                ),
                range(n_layers),
                parallel=n_parts >= 64,
            )
            layer_geoms = [layer.copper for layer in prepared]
            layer_narrow_traces = [layer.narrow for layer in prepared]
            layer_wide_parts = [layer.wide for layer in prepared]

        if has_direct_masks:
            first_mask = np.asarray(layer_specs[0].copper_mask, dtype=bool)
            if first_mask.ndim != 2:
                raise ValueError("Direct copper_mask must be a 2D boolean array.")
            ny, nx = first_mask.shape
            total_cells = n_layers * ny * nx
            if total_cells > max_grid_cells:
                raise GridLimitError.for_shape(n_layers, ny, nx, max_grid_cells)
            xmin, ymin = (bounds_mm[0], bounds_mm[1]) if bounds_mm is not None else (0.0, 0.0)
            x_coords_mm = xmin + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
            y_coords_mm = ymin + (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm
            copper_mask = np.stack(
                [np.asarray(spec.copper_mask, dtype=bool) for spec in layer_specs],
                axis=0,
            )
        else:
            if bounds_mm is None:
                all_bounds = [layer.bounds for layer in prepared if layer.bounds is not None]
                if not all_bounds:
                    raise EmptyCopperError("No valid copper geometry found on any layer.")
                xmin = min(b[0] for b in all_bounds)
                ymin = min(b[1] for b in all_bounds)
                xmax = max(b[2] for b in all_bounds)
                ymax = max(b[3] for b in all_bounds)
            else:
                xmin, ymin, xmax, ymax = (float(v) for v in bounds_mm)
                if xmax <= xmin or ymax <= ymin:
                    raise ValueError("bounds_mm must satisfy xmax > xmin and ymax > ymin.")

            xmin, ymin, nx, ny, dx_mm, dy_mm = _fit_grid(
                (xmin, ymin, xmax, ymax),
                dx_mm,
                dy_mm,
                n_layers,
                max_grid_cells,
                auto_coarsen,
                grid_origin_mm,
            )

            x_coords_mm = xmin + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
            y_coords_mm = ymin + (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm
            if use_cut_cells:
                return cls._from_cut_cells(
                    layer_specs,
                    layer_geoms,
                    via_specs,
                    layer_names,
                    layer_z_mm,
                    x_coords_mm,
                    y_coords_mm,
                    dx_mm,
                    dy_mm,
                )

            # A GEOS prepared polygon must have one owner during sampling.
            # Share the resulting read-only mask, never concurrent queries.
            def void_mask(geom):
                if geom is None:
                    return None
                return rasterize_layers_parallel([geom], x_coords_mm, y_coords_mm, dx_mm, dy_mm)[0]

            def recover(i: int) -> None:
                _recover_layer_features(
                    layer_specs[i], prepared[i], copper_mask[i],
                    x_coords_mm, y_coords_mm, dx_mm, dy_mm, void_masks[i],
                )

            with geometry_stage("solver.copper_raster", n_layers * ny * nx):
                copper_mask = rasterize_layers_parallel(
                    layer_geoms, x_coords_mm, y_coords_mm, dx_mm, dy_mm
                )
                void_masks = _distinct_layer_map(
                    void_mask,
                    [
                        v if spec.traces and not v.is_empty else None
                        for spec, v in zip(layer_specs, voids, strict=True)
                    ],
                    id,
                    parallel=n_parts >= 64,
                )
                geometry_map(recover, range(n_layers), parallel=n_parts >= 64)

        if not np.any(copper_mask):
            raise EmptyCopperError("Rasterized copper mask is empty on all layers.")

        copper_coords = np.argwhere(copper_mask)
        n_copper = len(copper_coords)
        cell_id = np.full((n_layers, ny, nx), -1, dtype=np.int64)
        cell_id[copper_mask] = np.arange(n_copper, dtype=np.int64)

        dx_m = mm_to_m(dx_mm)
        dy_m = mm_to_m(dy_mm)
        thicknesses_m = np.array([spec.thickness_m for spec in layer_specs], dtype=np.float64)

        x_valid = (cell_id[:, :, :-1] >= 0) & (cell_id[:, :, 1:] >= 0)
        u_x = cell_id[:, :, :-1][x_valid]
        v_x = cell_id[:, :, 1:][x_valid]
        l_x = np.broadcast_to(np.arange(n_layers)[:, None, None], (n_layers, ny, nx - 1))[x_valid]
        geom_x = thicknesses_m[l_x] * (dy_m / dx_m)

        y_valid = (cell_id[:, :-1, :] >= 0) & (cell_id[:, 1:, :] >= 0)
        u_y = cell_id[:, :-1, :][y_valid]
        v_y = cell_id[:, 1:, :][y_valid]
        l_y = np.broadcast_to(np.arange(n_layers)[:, None, None], (n_layers, ny - 1, nx))[y_valid]
        geom_y = thicknesses_m[l_y] * (dx_m / dy_m)

        conductance_scale: np.ndarray | None = None
        if not has_direct_masks and any(len(group) for group in layer_narrow_traces):
            cell_frac = _sub_cell_copper_fraction(
                copper_mask,
                layer_narrow_traces,
                layer_wide_parts,
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
                cap_style=trace_cap_style,
            )
            if cell_frac is not None:
                conductance_scale = cell_frac
                frac_flat = cell_frac[copper_mask]
                fu, fv = frac_flat[u_x], frac_flat[v_x]
                geom_x = geom_x * (2.0 * fu * fv / (fu + fv))
                fu, fv = frac_flat[u_y], frac_flat[v_y]
                geom_y = geom_y * (2.0 * fu * fv / (fu + fv))

        u_via, v_via, via_meta = via_stencils(
            via_specs,
            layer_names,
            layer_z_mm,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            copper_mask,
            cell_id,
        )
        all_u = np.concatenate([u_x, u_y, u_via])
        all_v = np.concatenate([v_x, v_y, v_via])
        adj_rows = np.concatenate([all_u, all_v])
        adj_cols = np.concatenate([all_v, all_u])
        adj_data = np.ones(len(adj_rows), dtype=np.int8)
        adj = coo_matrix((adj_data, (adj_rows, adj_cols)), shape=(n_copper, n_copper)).tocsr()
        n_comp, labels = connected_components(adj, directed=False)

        for array in (
            thicknesses_m,
            x_coords_mm,
            y_coords_mm,
            copper_mask,
            copper_coords,
            cell_id,
            u_x,
            v_x,
            geom_x,
            u_y,
            v_y,
            geom_y,
            u_via,
            v_via,
            labels,
            conductance_scale,
        ):
            if array is not None:
                array.setflags(write=False)
        return cls(
            layer_names,
            thicknesses_m,
            layer_z_mm,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            copper_mask,
            copper_coords,
            cell_id,
            u_x,
            v_x,
            geom_x,
            u_y,
            v_y,
            geom_y,
            u_via,
            v_via,
            tuple(via_meta),
            n_comp,
            labels,
            conductance_scale,
            tuple(CU_ALPHA_20C if s.tcr_per_c is None else s.tcr_per_c for s in layer_specs),
        )

    def _sigma_nodes(self, temp_field: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        alpha = np.array(self.tcr or [CU_ALPHA_20C])[:, None, None]
        sigma_field = 1.0 / (copper_resistivity(20.0) * (1.0 + alpha * (temp_field - 20.0)))
        sigma_flat = self.node_values(sigma_field)
        if self.piece_temperature_c is not None:
            ids, temps = self.piece_temperature_c
            alpha_piece = np.broadcast_to(alpha[:, 0, 0], (len(self.layer_names),))[self.copper_coords[ids, 0]]
            sigma_flat[ids] = 1 / (copper_resistivity(20.) * (1 + alpha_piece * (temps - 20.)))
        if not np.all(np.isfinite(sigma_flat)) or np.any(sigma_flat <= 0.0):
            raise ValueError("Invalid temperature field produced non-positive copper conductivity.")
        return sigma_field, sigma_flat

    def node_temperatures(self, temp_field: np.ndarray) -> np.ndarray:
        temp_flat = self.node_values(temp_field)
        if self.piece_temperature_c is not None:
            ids, temps = self.piece_temperature_c
            temp_flat[ids] = temps
        return temp_flat

    def _via_conductances(self, temp_field: np.ndarray) -> tuple[np.ndarray, list[list[float]]]:
        temp_flat = self.node_temperatures(temp_field)
        g_via = np.empty(len(self.u_via), dtype=np.float64)
        via_seg_r: list[list[float]] = []
        for meta in self.via_meta:
            seg_r_list: list[float] = []
            for seg in meta.segments:
                seg_temp_c = 0.5 * float(np.mean(temp_flat[seg.u_cells] + temp_flat[seg.v_cells]))
                r_seg = seg.r_seg_20c * (1.0 + CU_ALPHA_20C * (seg_temp_c - 20.0))
                g_per_pair = (1.0 / r_seg) / float(len(seg.u_cells))
                g_via[seg.edge_start : seg.edge_end] = g_per_pair
                seg_r_list.append(r_seg)
            via_seg_r.append(seg_r_list)
        return g_via, via_seg_r

    def conductances(
        self, temp_field: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[list[float]]]:
        """Evaluate the same temperature law on global and refined grids (lattice view)."""
        sigma_field, sigma_flat = self._sigma_nodes(temp_field)
        s_x1 = sigma_flat[self.u_x]
        s_x2 = sigma_flat[self.v_x]
        g_x = ((2.0 * s_x1 * s_x2) / (s_x1 + s_x2)) * self.geom_x
        s_y1 = sigma_flat[self.u_y]
        s_y2 = sigma_flat[self.v_y]
        g_y = ((2.0 * s_y1 * s_y2) / (s_y1 + s_y2)) * self.geom_y
        g_via, via_seg_r = self._via_conductances(temp_field)
        return sigma_field, g_x, g_y, g_via, via_seg_r

    def dc_conductances(
        self, temp_field: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[list[float]]]:
        """Exact DC in-plane branch conductances in ``inplane_operator`` order, plus barrels."""
        sigma_field, sigma_flat = self._sigma_nodes(temp_field)
        u, v, geom, owner = self.inplane_operator()
        s1, s2 = sigma_flat[u], sigma_flat[v]
        sigma_edge = (2.0 * s1 * s2) / (s1 + s2)
        owned = owner >= 0
        if np.any(owned):
            sigma_edge = np.where(owned, sigma_flat[np.maximum(owner, 0)], sigma_edge)
        g_via, via_seg_r = self._via_conductances(temp_field)
        return sigma_field, sigma_edge * geom, g_via, via_seg_r

    @classmethod
    def _from_cut_cells(
        cls,
        layer_specs: Sequence[LayerCopperSpec],
        layer_geoms: Sequence[BaseGeometry],
        via_specs: Sequence[ViaSpec],
        layer_names: tuple[str, ...],
        layer_z_mm: tuple[float, ...],
        x_coords_mm: np.ndarray,
        y_coords_mm: np.ndarray,
        dx_mm: float,
        dy_mm: float,
    ) -> CopperMesh:
        n_layers = len(layer_specs)
        ny, nx = len(y_coords_mm), len(x_coords_mm)
        thicknesses_m = np.array([spec.thickness_m for spec in layer_specs], dtype=np.float64)
        # Only identical, ordered geometry on this same grid can reuse a cut.
        # Thickness, via stencils and node numbering remain layer-specific.
        counts = Counter(shapely.get_num_coordinates(layer_geoms))

        def cut_key(geom):
            size = shapely.get_num_coordinates(geom)
            if counts[size] == 1:
                return size
            return shapely.get_precision(geom), geom.wkb

        parts = _distinct_layer_map(
            lambda geom: discretize_layer_cut_cells(geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm),
            layer_geoms,
            cut_key,
            parallel=n_layers * ny * nx >= 65536,
        )
        copper_mask = np.zeros((n_layers, ny, nx), dtype=bool)
        area_map = np.zeros((n_layers, ny, nx), dtype=np.float64)

        def fill_layer(l_idx):
            d = parts[l_idx]
            copper_mask[l_idx] = d.full
            copper_mask[l_idx, d.piece_rows, d.piece_cols] = True
            area_map[l_idx][d.full] = dx_mm * dy_mm
            np.add.at(area_map[l_idx], (d.piece_rows, d.piece_cols), d.piece_areas_mm2)

        geometry_map(fill_layer, range(n_layers), parallel=n_layers * ny * nx >= 65536)
        if not np.any(copper_mask):
            raise EmptyCopperError("Rasterized copper mask is empty on all layers.")

        primary = np.argwhere(copper_mask)
        n_cells = len(primary)
        cell_id = np.full((n_layers, ny, nx), -1, dtype=np.int64)
        cell_id[copper_mask] = np.arange(n_cells, dtype=np.int64)

        # Map local (per-layer) node numbers to global ids. Largest piece of a cell owns the
        # cell's raster node; further pieces become extra nodes after all cells.
        local_maps: list[np.ndarray] = []
        extra_coords: list[tuple[int, int, int]] = []
        extra_area: list[float] = []
        cut_cells: dict[tuple[int, int, int], tuple[tuple[int, Polygon, float], ...]] = {}
        for l_idx, d in enumerate(parts):
            fr, fc = np.nonzero(d.full)
            mapping = np.empty(d.n_full + d.n_pieces, dtype=np.int64)
            mapping[: d.n_full] = cell_id[l_idx, fr, fc]
            seen: dict[tuple[int, int], list[tuple[int, Polygon, float]]] = {}
            for k in range(d.n_pieces):
                r, c = int(d.piece_rows[k]), int(d.piece_cols[k])
                bucket = seen.setdefault((r, c), [])
                if not bucket:
                    gid = int(cell_id[l_idx, r, c])
                else:
                    gid = n_cells + len(extra_coords)
                    extra_coords.append((l_idx, r, c))
                    extra_area.append(float(d.piece_areas_mm2[k]))
                mapping[d.n_full + k] = gid
                bucket.append((gid, d.piece_polygons[k], float(d.piece_areas_mm2[k])))
            for (r, c), bucket in seen.items():
                cut_cells[(l_idx, r, c)] = tuple(bucket)
            local_maps.append(mapping)

        if extra_coords:
            copper_coords = np.vstack((primary, np.asarray(extra_coords, dtype=np.int64)))
        else:
            copper_coords = primary
        n_nodes = len(copper_coords)
        node_area = np.empty(n_nodes, dtype=np.float64)
        node_area[:n_cells] = dx_mm * dy_mm
        for bucket in cut_cells.values():
            node_area[bucket[0][0]] = bucket[0][2]
        if extra_area:
            node_area[n_cells:] = extra_area

        aspect = (dy_mm / dx_mm, dx_mm / dy_mm)
        lat_u: list[list[np.ndarray]] = [[], []]
        lat_v: list[list[np.ndarray]] = [[], []]
        lat_g: list[list[np.ndarray]] = [[], []]
        lat_lo: list[list[np.ndarray]] = [[], []]
        dc_u, dc_v, dc_g, dc_o = [], [], [], []
        for l_idx, (d, mapping) in enumerate(zip(parts, local_maps, strict=True)):
            t = thicknesses_m[l_idx]
            for axis in (0, 1):
                sel = d.reg_axis == axis
                ru, rv = mapping[d.reg_u[sel]], mapping[d.reg_v[sel]]
                rg = np.full(len(ru), t * aspect[axis])
                osel = d.open_axis == axis
                lat_u[axis].append(np.concatenate((ru, mapping[d.open_u[osel]])))
                lat_v[axis].append(np.concatenate((rv, mapping[d.open_v[osel]])))
                lat_g[axis].append(np.concatenate((rg, t * d.open_factor[osel])))
                tangent = (y_coords_mm, x_coords_mm)[axis]
                lo = tangent[copper_coords[ru, 1 + axis]] - 0.5 * (dy_mm, dx_mm)[axis]
                lat_lo[axis].append(np.concatenate((lo, d.open_lo_mm[osel])))
                dc_u.append(ru)
                dc_v.append(rv)
                dc_g.append(rg)
                dc_o.append(np.full(len(ru), -1, dtype=np.int64))
            dc_u.append(mapping[d.cut_u])
            dc_v.append(mapping[d.cut_v])
            dc_g.append(t * d.cut_w)
            dc_o.append(mapping[d.cut_owner])

        def cat(items: list[np.ndarray], dtype: type) -> np.ndarray:
            return np.concatenate(items).astype(dtype) if items else np.zeros(0, dtype=dtype)

        u_x, v_x, geom_x = cat(lat_u[0], np.int64), cat(lat_v[0], np.int64), cat(lat_g[0], float)
        u_y, v_y, geom_y = cat(lat_u[1], np.int64), cat(lat_v[1], np.int64), cat(lat_g[1], float)
        lo_x, lo_y = cat(lat_lo[0], float), cat(lat_lo[1], float)
        dcu, dcv = cat(dc_u, np.int64), cat(dc_v, np.int64)
        dcg, dco = cat(dc_g, float), cat(dc_o, np.int64)

        u_via, v_via, via_meta = via_stencils(
            via_specs,
            layer_names,
            layer_z_mm,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            copper_mask,
            cell_id,
            pieces=cut_cells,
        )
        all_u = np.concatenate([dcu, u_via])
        all_v = np.concatenate([dcv, v_via])
        adj = coo_matrix(
            (
                np.ones(2 * len(all_u), dtype=np.int8),
                (np.concatenate([all_u, all_v]), np.concatenate([all_v, all_u])),
            ),
            shape=(n_nodes, n_nodes),
        ).tocsr()
        n_comp, labels = connected_components(adj, directed=False)

        # Per-cell copper area fraction (thermal copper fill / legacy width factor).
        conductance_scale = np.where(
            copper_mask, np.clip(area_map / (dx_mm * dy_mm), 0.02, 1.0), 1.0
        )
        for array in (
            thicknesses_m,
            x_coords_mm,
            y_coords_mm,
            copper_mask,
            copper_coords,
            cell_id,
            u_x,
            v_x,
            geom_x,
            u_y,
            v_y,
            geom_y,
            u_via,
            v_via,
            labels,
            conductance_scale,
            dcu,
            dcv,
            dcg,
            dco,
            lo_x,
            lo_y,
            node_area,
        ):
            array.setflags(write=False)
        return cls(
            layer_names,
            thicknesses_m,
            layer_z_mm,
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            copper_mask,
            copper_coords,
            cell_id,
            u_x,
            v_x,
            geom_x,
            u_y,
            v_y,
            geom_y,
            u_via,
            v_via,
            tuple(via_meta),
            n_comp,
            labels,
            conductance_scale,
            tuple(CU_ALPHA_20C if s.tcr_per_c is None else s.tcr_per_c for s in layer_specs),
            dcu,
            dcv,
            dcg,
            dco,
            node_area,
            cut_cells,
            lo_x,
            lo_y,
        )

    def resolve_terminal_nodes(self, layer_idx: int, region: Any) -> tuple[np.ndarray, np.ndarray]:
        """Copper nodes a terminal binds to on one layer, with normalized weights.

        Without cut cells this is the legacy footprint (raster cells, uniform weights). With
        cut cells only the pieces the region geometrically overlaps are bound, weighted by
        overlap area, so a pad never shorts to copper across a sub-cell insulating moat.
        """
        if isinstance(region, NodeSet):
            ids = np.unique(np.asarray(region.nodes, dtype=np.int64))
            return ids, np.full(len(ids), 1.0 / max(len(ids), 1))
        mask = (
            _terminal_to_mask(region, self.x_coords_mm, self.y_coords_mm, self.dx_mm, self.dy_mm)
            & self.copper_mask[layer_idx]
        )
        geom = None if isinstance(region, np.ndarray) else _terminal_geometry(region)
        if not self.cut_cells or geom is None or geom.is_empty:
            ids = self.cell_id[layer_idx, mask]
            return ids, np.full(len(ids), 1.0 / max(len(ids), 1))
        ids, weights = self._resolve_cut_terminal(layer_idx, geom, mask)
        return ids, weights

    def _resolve_cut_terminal(
        self, layer_idx: int, geom: BaseGeometry, mask: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray]:
        dx, dy = self.dx_mm, self.dy_mm
        xs, ys = self.x_coords_mm, self.y_coords_mm
        ny, nx = mask.shape
        x0, y0 = float(xs[0]) - 0.5 * dx, float(ys[0]) - 0.5 * dy
        minx, miny, maxx, maxy = geom.bounds
        c0 = max(0, int(math.floor((minx - x0) / dx)) - 1)
        c1 = min(nx, int(math.ceil((maxx - x0) / dx)) + 1)
        r0 = max(0, int(math.floor((miny - y0) / dy)) - 1)
        r1 = min(ny, int(math.ceil((maxy - y0) / dy)) + 1)
        has_area = geom.area > 0.0
        core = geom
        if has_area:
            margin = min(0.05, 0.25 * min(maxx - minx, maxy - miny))
            shrunk = geom.buffer(-margin) if margin > 0.0 else geom
            if not shrunk.is_empty:
                core = shrunk
        cand = np.zeros((ny, nx), dtype=bool)
        if c0 < c1 and r0 < r1:
            rr, cc = np.meshgrid(np.arange(r0, r1), np.arange(c0, c1), indexing="ij")
            boxes = shapely.box(
                xs[cc] - 0.5 * dx, ys[rr] - 0.5 * dy, xs[cc] + 0.5 * dx, ys[rr] + 0.5 * dy
            )
            hit = shapely.intersects(geom, boxes)
            cand[r0:r1, c0:c1] = hit
        cand = (cand | mask) & self.copper_mask[layer_idx]
        cell_area = dx * dy

        def collect(test: BaseGeometry) -> tuple[list[int], list[float]]:
            nodes: list[int] = []
            weights: list[float] = []
            for r, c in zip(*np.nonzero(cand), strict=True):
                key = (layer_idx, int(r), int(c))
                pieces = self.cut_cells.get(key)
                cell = box(xs[c] - 0.5 * dx, ys[r] - 0.5 * dy, xs[c] + 0.5 * dx, ys[r] + 0.5 * dy)
                options = (
                    pieces if pieces else ((int(self.cell_id[key]), cell, cell_area),)
                )
                for node, poly, _ in options:
                    if has_area:
                        if poly.intersection(test).area <= 1.0e-9 * cell_area:
                            continue
                        weights.append(poly.intersection(geom).area)
                    else:
                        if poly.distance(test) > 1.0e-9:
                            continue
                        weights.append(1.0)
                    nodes.append(int(node))
            return nodes, weights

        nodes, weights = collect(core)
        if not nodes and core is not geom:
            nodes, weights = collect(geom)
        if not nodes:
            # Zero-area or off-copper region: bind the nearest piece of each footprint cell.
            for r, c in zip(*np.nonzero(mask), strict=True):
                key = (layer_idx, int(r), int(c))
                pieces = self.cut_cells.get(key)
                if not pieces:
                    nodes.append(int(self.cell_id[key]))
                else:
                    best = min(pieces, key=lambda item: item[1].distance(geom))
                    nodes.append(int(best[0]))
                weights.append(1.0)
        if not nodes:
            return np.zeros(0, dtype=np.int64), np.zeros(0)
        ids = np.asarray(nodes, dtype=np.int64)
        w = np.asarray(weights, dtype=np.float64)
        uniq, inv = np.unique(ids, return_inverse=True)
        agg = np.zeros(len(uniq))
        np.add.at(agg, inv, w)
        total = float(agg.sum())
        if not np.all(agg > 0.0) or total <= 0.0:
            agg = np.ones(len(uniq))
            total = float(len(uniq))
        return uniq, agg / total






def _common_grid(
    board: BoardGeometry, dx_mm: float, max_grid_cells: int
) -> tuple[tuple[float, float, float, float], np.ndarray, np.ndarray]:
    """Shared grid bounds and cell centers, matching `solve_dc_ir_25d` gridding exactly."""
    x0, y0, x1, y1 = _board_extent_mm(board)
    bounds = (x0 - dx_mm, y0 - dx_mm, x1 + dx_mm, y1 + dx_mm)
    nx = max(1, int(math.ceil((bounds[2] - bounds[0]) / dx_mm - 1.0e-9)))
    ny = max(1, int(math.ceil((bounds[3] - bounds[1]) / dx_mm - 1.0e-9)))
    if nx * ny * len(board.copper_layers()) > max_grid_cells:
        raise GridLimitError.for_shape(len(board.copper_layers()), ny, nx, max_grid_cells)
    xs = bounds[0] + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
    ys = bounds[1] + (np.arange(ny, dtype=np.float64) + 0.5) * dx_mm
    return bounds, xs, ys


class BoardDiscretization:
    """A bounded board snapshot with one lazily built copper graph per requested net."""

    def __init__(
        self,
        board: BoardGeometry,
        dx_mm: float,
        max_grid_cells: int = 500_000,
        *,
        use_cut_cells: bool = False,
    ):
        if not board.copper_layers() or not math.isfinite(dx_mm) or dx_mm <= 0:
            raise ValueError("A copper stack and positive finite spacing are required.")
        # Copy all mutable containers, but retain deeply immutable frozen
        # dataclasses so board snapshots stay O(N_objects) instead of copying
        # hundreds of thousands of (x, y) coordinate tuples. Mutable list
        # endpoints still get deep-copied for modification detection.
        def _pt_tuple(pts: Any) -> bool:
            return type(pts) is tuple and all(type(pt) is tuple for pt in pts)

        def _immutable_poly(p: Any) -> bool:
            return (
                type(p) is CopperPolygon
                and _pt_tuple(p.exterior_mm)
                and type(p.holes_mm) is tuple
                and all(_pt_tuple(h) for h in p.holes_mm)
            )

        immutable: dict[int, Any] = {
            id(t): t
            for t in board.traces
            if type(t) is TraceSegment and type(t.start_mm) is tuple and type(t.end_mm) is tuple
        }
        immutable.update((id(v), v) for v in board.vias if type(v) is Via)
        for p in board.polygons:
            if _immutable_poly(p):
                immutable[id(p)] = p
        for pad in board.pads:
            if (
                type(pad) is Pad
                and type(pad.copper_polygons) is tuple
                and all(_immutable_poly(cp) for cp in pad.copper_polygons)
                and _pt_tuple(pad.drill_outline_mm)
            ):
                immutable[id(pad)] = pad
        for layer in board.stackup:
            if type(layer) is StackupLayer and type(layer.assumed) is tuple:
                immutable[id(layer)] = layer
        for info in board.nets.values():
            if type(info) is NetInfo:
                immutable[id(info)] = info
        for ko in board.keepouts:
            if (
                type(ko) is KeepoutRegion
                and _pt_tuple(ko.exterior_mm)
                and type(ko.prohibit_types) is tuple
            ):
                immutable[id(ko)] = ko
        for pr in board.pours:
            if type(pr) is PourRegion and _pt_tuple(pr.exterior_mm):
                immutable[id(pr)] = pr
        if (
            type(board.outline) is BoardOutline
            and _pt_tuple(board.outline.exterior_mm)
            and type(board.outline.cutouts_mm) is tuple
            and all(_pt_tuple(c) for c in board.outline.cutouts_mm)
        ):
            immutable[id(board.outline)] = board.outline
        for st in board.silkscreen_texts:
            if type(st) is SilkscreenText:
                immutable[id(st)] = st
        for nc in board.net_classes:
            if type(nc) is NetClassSpec and type(nc.nets) is tuple:
                immutable[id(nc)] = nc
        if type(board.design_rules) is BoardDesignRules:
            immutable[id(board.design_rules)] = board.design_rules
        for comp in board.components:
            if type(comp.footprint_graphics) is tuple:
                for fg in comp.footprint_graphics:
                    if (
                        type(fg) is FootprintGraphic
                        and type(fg.paths_mm) is tuple
                        and all(_pt_tuple(path) for path in fg.paths_mm)
                    ):
                        immutable[id(fg)] = fg
            if type(comp.model_3d) is Model3DBinding:
                immutable[id(comp.model_3d)] = comp.model_3d
        self._snapshot = deepcopy(board, immutable)
        self.dx_mm = dx_mm
        self.max_grid_cells = max_grid_cells
        self.use_cut_cells = bool(use_cut_cells)
        self.bounds_mm, self.x_coords_mm, self.y_coords_mm = _common_grid(
            self._snapshot, dx_mm, max_grid_cells
        )
        self.x_coords_mm.setflags(write=False)
        self.y_coords_mm.setflags(write=False)
        self._nets: dict[str, CopperMesh] = {}
        self._layer_names = tuple(layer.name for layer in self._snapshot.copper_layers())
        self._cache_lock = Lock()
        self._net_locks: dict[str, Lock] = {}
        self._geometry: _BoardGeometryIndex | None = None
        self._fill_lock = Lock()
        self._fill: np.ndarray | None = None

    def check_board(self, board: BoardGeometry) -> None:
        if board != self._snapshot:
            raise ValueError("Board changed. Rebuild the discretization before solving.")

    def _geometry_index(self) -> _BoardGeometryIndex:
        with self._cache_lock:
            if self._geometry is None:
                self._geometry = _BoardGeometryIndex(self._snapshot)
            return self._geometry

    def copper(self, net: str) -> CopperMesh:
        require_assigned_net(net)
        with self._cache_lock:
            if net in self._nets:
                return self._nets[net]
            lock = self._net_locks.setdefault(net, Lock())
        # Only equal keys serialize. A failed construction publishes nothing.
        with lock:
            with self._cache_lock:
                if net in self._nets:
                    return self._nets[net]
            layers, vias = build_board_layer_specs(
                self._snapshot, net, _index=self._geometry_index()
            )
            mesh = CopperMesh.from_specs(
                layers,
                vias,
                dx_mm=self.dx_mm,
                dy_mm=self.dx_mm,
                bounds_mm=self.bounds_mm,
                max_grid_cells=self.max_grid_cells,
                use_cut_cells=self.use_cut_cells,
            )
            with self._cache_lock:
                self._nets[net] = mesh
            return mesh

    def _build_ownership(self) -> np.ndarray:
        return _rasterize_board_copper_fill(
            self._snapshot,
            self._layer_names,
            self.x_coords_mm,
            self.y_coords_mm,
            self.dx_mm,
            self.dx_mm,
            _poly_cache=self._geometry_index().polygon,
        )

    def board_copper_fill(self, solved_copper: Mapping[str, Any] | None = None) -> np.ndarray:
        """Cache physical area once. Electrical conductance is not a coverage fraction."""
        solved = solved_copper or {}
        for result in solved.values():
            if (
                result.layer_names != self._layer_names
                or result.dx_mm != self.dx_mm
                or result.dy_mm != self.dx_mm
                or not np.array_equal(result.x_coords_mm, self.x_coords_mm)
                or not np.array_equal(result.y_coords_mm, self.y_coords_mm)
            ):
                raise ValueError("Thermal and electrical lattices must coincide.")
        with self._fill_lock:
            if self._fill is None:
                size = len(self._layer_names) * len(self.x_coords_mm) * len(self.y_coords_mm)
                with geometry_stage("solver.copper_ownership", size):
                    fill = self._build_ownership()
                fill.setflags(write=False)
                self._fill = fill
            return self._fill
