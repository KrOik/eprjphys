"""Terminal-independent 2.5D copper geometry, cell graph and distributed barrel stencils."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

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
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m, oz_to_m
from eprjphys.solvers.analytical import copper_resistivity, via_barrel_resistance_ohm
from eprjphys.solvers.cut_cell_2d import discretize_layer_cut_cells
from eprjphys.solvers.dc_types import DcIr25DResult
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.raster_ops import (
    LayerSpatialIndex,
    geometry_map,
    geometry_stage,
    grid_windows,
    rasterize_layers_parallel,
    rasterize_small_parts,
    rasterize_traces_supercover_batch,
    small_parts,
    supercover_cells,
    window_cells,
)

Point2D = tuple[float, float]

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


_MULTILAYER_NAMES: frozenset[str] = frozenset(
    {"multi-layer", "multilayer", "multi", "all", "through", "tht"}
)


@dataclass(slots=True)
class LayerCopperSpec:
    """Copper geometry specification for a single PCB layer."""

    name: str
    thickness_m: float
    polygons: Sequence[Any] = ()
    traces: Sequence[Any] = ()
    antipads: Sequence[Any] = ()
    z_mm: float | None = None
    copper_mask: np.ndarray | None = None
    tcr_per_c: float | None = None


@dataclass(frozen=True, slots=True)
class ViaSpec:
    """Vertical plated via coupling copper layers between start_layer and end_layer."""

    x_mm: float
    y_mm: float
    drill_mm: float
    start_layer: str
    end_layer: str
    pad_mm: float = 0.0
    plating_m: float = 20.0e-6
    barrel_length_m: float | None = None
    via_id: str = ""
    net: str = ""
    fill_sigma_s_per_m: float = 0
    fill_k_w_per_mk: float = 0


def _extract_polygonal_direct(geom: BaseGeometry | None) -> BaseGeometry:
    """Repair dirty geometry directly via make_valid / buffer(0) without hole decomposition."""
    if geom is None or geom.is_empty:
        return Polygon()
    cleaned = geom
    if not cleaned.is_valid:
        cleaned = shapely.make_valid(cleaned)
        if not cleaned.is_valid:
            cleaned = cleaned.buffer(0.0)
    if isinstance(cleaned, (Polygon, MultiPolygon)):
        return cleaned
    if hasattr(cleaned, "geoms"):
        polys = [
            g for g in cleaned.geoms if isinstance(g, (Polygon, MultiPolygon)) and not g.is_empty
        ]
        if not polys:
            return Polygon()
        return unary_union(polys)
    return Polygon()


def _repair_polygon_with_holes(
    exterior_mm: Sequence[Point2D],
    holes_mm: Sequence[Sequence[Point2D]],
) -> BaseGeometry:
    """Repair perforated pours in O(H_dirty) instead of O(H^2) full-plane linework noding.

    Overlapping or exterior-touching antipad cutouts make a Multi-hole Polygon invalid,
    causing GEOS `make_valid` (linework) to node every hole ring against the entire plane
    AND invert even-parity overlaps into spurious copper islands. Isolating only overlapping
    or boundary-crossing holes keeps clean interior rings intact and subtracts dirty cutouts.
    """
    ext_raw = Polygon(exterior_mm)
    ext = _extract_polygonal_direct(ext_raw)
    if ext.is_empty or not holes_mm:
        return ext
    h_polys = np.asarray([Polygon(h) for h in holes_mm], dtype=object)
    bad_h = ~shapely.is_valid(h_polys)
    if np.any(bad_h):
        h_polys[bad_h] = [_extract_polygonal_direct(g) for g in shapely.make_valid(h_polys[bad_h])]
    empty_h = shapely.is_empty(h_polys)
    if np.all(empty_h):
        return ext
    dirty = bad_h | empty_h
    h_tree = shapely.STRtree(h_polys)
    ia, ib = h_tree.query(h_polys)
    diff_pairs = ia < ib
    if np.any(diff_pairs):
        u_h, v_h = ia[diff_pairs], ib[diff_pairs]
        ov = shapely.intersects(h_polys[u_h], h_polys[v_h])
        if np.any(ov):
            dirty[u_h[ov]] = True
            dirty[v_h[ov]] = True
    ext_bnd = ext.boundary
    shapely.prepare(ext_bnd)
    shapely.prepare(ext)
    undirty = np.flatnonzero(~dirty)
    if len(undirty):
        sub_h = h_polys[undirty]
        cross_ext = shapely.intersects(ext_bnd, sub_h) | ~shapely.covers(
            ext, shapely.point_on_surface(sub_h)
        )
        if np.any(cross_ext):
            dirty[undirty[cross_ext]] = True
    clean_idx = np.flatnonzero(~dirty)
    if isinstance(ext, Polygon) and len(ext.interiors) == 0 and len(clean_idx):
        base: BaseGeometry = Polygon(ext.exterior, [holes_mm[i] for i in clean_idx.tolist()])
        if not base.is_valid:
            base = _extract_polygonal_direct(ext.difference(shapely.union_all(h_polys[clean_idx])))
    else:
        base = ext
        if len(clean_idx):
            base = _extract_polygonal_direct(base.difference(shapely.union_all(h_polys[clean_idx])))
    dirty_valid = h_polys[dirty & ~empty_h]
    if len(dirty_valid):
        base = _extract_polygonal_direct(base.difference(shapely.union_all(dirty_valid)))
    return base


def _extract_polygonal(geom: BaseGeometry | None) -> BaseGeometry:
    """Clean dirty geometry via make_valid / buffer(0) and keep polygonal parts only."""
    if geom is None or geom.is_empty:
        return Polygon()
    if not geom.is_valid and isinstance(geom, Polygon) and len(geom.interiors) >= 32:
        ext_pts = list(geom.exterior.coords)
        hole_pts = [list(r.coords) for r in geom.interiors]
        return _repair_polygon_with_holes(ext_pts, hole_pts)
    return _extract_polygonal_direct(geom)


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


def _to_polygon_geom(item: Any) -> BaseGeometry:
    """Convert raw polygon specs, CopperPolygon, circle tuples, or Shapely geoms to polygons."""
    if isinstance(item, BaseGeometry):
        return _extract_polygonal(item)
    if isinstance(item, CopperPolygon):
        if len(item.exterior_mm) < 3:
            return Polygon()
        holes = [h for h in item.holes_mm if len(h) >= 3]
        raw_poly = Polygon(item.exterior_mm, holes=holes)
        if raw_poly.is_valid:
            return raw_poly
        if len(holes) >= 16:
            return _repair_polygon_with_holes(item.exterior_mm, holes)
        return _extract_polygonal(raw_poly)
    if (
        isinstance(item, tuple)
        and len(item) == 3
        and all(isinstance(v, (int, float)) for v in item)
    ):
        cx, cy, radius = float(item[0]), float(item[1]), float(item[2])
        if radius <= 0.0:
            return Polygon()
        return Point(cx, cy).buffer(radius, quad_segs=16)
    if (
        isinstance(item, tuple)
        and len(item) == 4
        and all(isinstance(v, (int, float)) for v in item)
    ):
        cx, cy, w, h = (float(v) for v in item)
        if w <= 0.0 or h <= 0.0:
            return Polygon()
        return box(cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h)
    if isinstance(item, Sequence) and len(item) >= 3:
        return _extract_polygonal(Polygon(item))
    return Polygon()


def _trace_to_polygon(item: Any, cap_style: str = "round") -> BaseGeometry:
    """Convert TraceSegment, (start, end, width), or LineString into a polygonal copper strip."""
    if isinstance(item, TraceSegment):
        if item.width_mm <= 0.0:
            return Polygon()
        line = LineString([item.start_mm, item.end_mm])
        if line.length == 0.0:
            return Point(item.start_mm).buffer(0.5 * item.width_mm, quad_segs=12)
        return _extract_polygonal(line.buffer(0.5 * item.width_mm, cap_style=cap_style))
    if isinstance(item, tuple) and len(item) == 3:
        p0, p1, width_mm = item
        width = float(width_mm)
        if width <= 0.0:
            return Polygon()
        line = LineString([p0, p1])
        if line.length == 0.0:
            return Point(p0).buffer(0.5 * width, quad_segs=12)
        return _extract_polygonal(line.buffer(0.5 * width, cap_style=cap_style))
    if isinstance(item, BaseGeometry):
        return _extract_polygonal(item)
    return Polygon()


def _coerce_layer_spec(spec: LayerCopperSpec | Mapping[str, Any]) -> LayerCopperSpec:
    if isinstance(spec, LayerCopperSpec):
        return spec
    if isinstance(spec, Mapping):
        thickness_m = spec.get("thickness_m")
        if thickness_m is None:
            weight_oz = float(spec.get("copper_oz", 1.0))
            thickness_m = oz_to_m(weight_oz)
        tcr_raw = spec.get("tcr_per_c")
        return LayerCopperSpec(
            name=str(spec["name"]),
            thickness_m=float(thickness_m),
            polygons=spec.get("polygons", ()),
            traces=spec.get("traces", ()),
            antipads=spec.get("antipads", ()),
            z_mm=float(spec["z_mm"]) if spec.get("z_mm") is not None else None,
            copper_mask=spec.get("copper_mask"),
            tcr_per_c=float(tcr_raw) if tcr_raw is not None else None,
        )
    raise TypeError(f"Unsupported layer specification type: {type(spec)!r}")


def _coerce_via_spec(item: ViaSpec | Via, idx: int) -> ViaSpec:
    if isinstance(item, ViaSpec):
        via_id = item.via_id or f"V{idx + 1}"
        if via_id == item.via_id:
            return item
        return ViaSpec(
            x_mm=item.x_mm,
            y_mm=item.y_mm,
            drill_mm=item.drill_mm,
            start_layer=item.start_layer,
            end_layer=item.end_layer,
            pad_mm=item.pad_mm,
            plating_m=item.plating_m,
            barrel_length_m=item.barrel_length_m,
            via_id=via_id,
            net=item.net,
            fill_sigma_s_per_m=item.fill_sigma_s_per_m,
            fill_k_w_per_mk=item.fill_k_w_per_mk,
        )
    if isinstance(item, Via):
        return ViaSpec(
            x_mm=item.x_mm,
            y_mm=item.y_mm,
            drill_mm=item.drill_mm,
            start_layer=item.start_layer,
            end_layer=item.end_layer,
            pad_mm=item.pad_mm,
            plating_m=item.plating_m,
            barrel_length_m=None,
            via_id=f"V{idx + 1}",
            net=item.net,
            fill_sigma_s_per_m=item.fill_sigma_s_per_m,
            fill_k_w_per_mk=item.fill_k_w_per_mk,
        )
    raise TypeError(f"Unsupported via specification type: {type(item)!r}")


def _resolve_layer_z_mm(
    layers: Sequence[LayerCopperSpec],
    default_board_thickness_mm: float,
) -> tuple[float, ...]:
    n = len(layers)
    if n == 0:
        return ()
    if all(layer.z_mm is not None for layer in layers):
        return tuple(float(layer.z_mm) for layer in layers)  # type: ignore[arg-type]
    if n == 1:
        return (0.0,)
    step = float(default_board_thickness_mm) / float(n - 1)
    return tuple(i * step for i in range(n))


def _iter_geom_parts(geom: BaseGeometry) -> list[BaseGeometry]:
    """Flatten MultiPolygon / GeometryCollection into leaf geometries."""
    if geom.is_empty:
        return []
    if hasattr(geom, "geoms"):
        parts: list[BaseGeometry] = []
        for sub in geom.geoms:  # type: ignore[attr-defined]
            parts.extend(_iter_geom_parts(sub))
        return parts
    return [geom]


def _rasterize_part_boxes(
    part: BaseGeometry,
    mask: np.ndarray,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    fallback_nearest: bool = False,
) -> None:
    """Mark cells whose interior overlaps a small/narrow or zero-area geometry."""
    ny, nx = mask.shape
    minx, miny, maxx, maxy = part.bounds
    x_origin = float(x_coords_mm[0]) - 0.5 * dx_mm
    y_origin = float(y_coords_mm[0]) - 0.5 * dy_mm
    c0 = max(0, int(math.floor((minx - x_origin) / dx_mm)) - 1)
    c1 = min(nx, int(math.ceil((maxx - x_origin) / dx_mm)) + 1)
    r0 = max(0, int(math.floor((miny - y_origin) / dy_mm)) - 1)
    r1 = min(ny, int(math.ceil((maxy - y_origin) / dy_mm)) + 1)
    if c0 >= c1 or r0 >= r1:
        return

    xs_sub = x_coords_mm[c0:c1]
    ys_sub = y_coords_mm[r0:r1]
    xx, yy = np.meshgrid(xs_sub, ys_sub)

    if part.area > 0.0:
        shrink = min(dx_mm, dy_mm) * 1.0e-4
        cell_boxes = shapely.box(
            xx - 0.5 * dx_mm + shrink,
            yy - 0.5 * dy_mm + shrink,
            xx + 0.5 * dx_mm - shrink,
            yy + 0.5 * dy_mm - shrink,
        )
        sub_mask = shapely.intersects(part, cell_boxes)
        if np.any(sub_mask):
            mask[r0:r1, c0:c1] |= sub_mask
            return

    eps = 1.0e-9
    cell_boxes = shapely.box(
        xx - 0.5 * dx_mm - eps,
        yy - 0.5 * dy_mm - eps,
        xx + 0.5 * dx_mm + eps,
        yy + 0.5 * dy_mm + eps,
    )
    sub_mask = shapely.intersects(part, cell_boxes)
    if np.any(sub_mask):
        mask[r0:r1, c0:c1] |= sub_mask
        return

    if fallback_nearest or part.area > 0.0:
        pt = part.representative_point()
        c_near = int(np.clip(np.argmin(np.abs(x_coords_mm - pt.x)), 0, nx - 1))
        r_near = int(np.clip(np.argmin(np.abs(y_coords_mm - pt.y)), 0, ny - 1))
        mask[r_near, c_near] = True


def _rasterize_trace_supercover(
    item: Any,
    mask: np.ndarray,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> None:
    """4-connected Amanatides-Woo DDA rasterization of a trace centerline."""
    if isinstance(item, TraceSegment):
        coords: list[Point2D] = [item.start_mm, item.end_mm]
    elif isinstance(item, tuple) and len(item) == 3:
        coords = [(float(item[0][0]), float(item[0][1])), (float(item[1][0]), float(item[1][1]))]
    elif isinstance(item, LineString):
        coords = [(float(x), float(y)) for x, y in item.coords]
    else:
        return

    ny, nx = mask.shape
    x_origin = float(x_coords_mm[0]) - 0.5 * dx_mm
    y_origin = float(y_coords_mm[0]) - 0.5 * dy_mm

    for (x0, y0), (x1, y1) in zip(coords[:-1], coords[1:], strict=True):
        fx0 = (float(x0) - x_origin) / dx_mm
        fy0 = (float(y0) - y_origin) / dy_mm
        fx1 = (float(x1) - x_origin) / dx_mm
        fy1 = (float(y1) - y_origin) / dy_mm

        c = int(np.clip(math.floor(fx0), 0, nx - 1))
        r = int(np.clip(math.floor(fy0), 0, ny - 1))
        c1 = int(np.clip(math.floor(fx1), 0, nx - 1))
        r1 = int(np.clip(math.floor(fy1), 0, ny - 1))

        mask[r, c] = True
        if c == c1 and r == r1:
            continue

        dfx = fx1 - fx0
        dfy = fy1 - fy0
        step_c = 1 if c1 > c else (-1 if c1 < c else 0)
        step_r = 1 if r1 > r else (-1 if r1 < r else 0)

        if step_c != 0 and abs(dfx) > 1.0e-12:
            next_x = float(c + 1) if step_c > 0 else float(c)
            t_max_x = abs((next_x - fx0) / dfx)
            t_delta_x = abs(1.0 / dfx)
        else:
            t_max_x = math.inf
            t_delta_x = math.inf

        if step_r != 0 and abs(dfy) > 1.0e-12:
            next_y = float(r + 1) if step_r > 0 else float(r)
            t_max_y = abs((next_y - fy0) / dfy)
            t_delta_y = abs(1.0 / dfy)
        else:
            t_max_y = math.inf
            t_delta_y = math.inf

        max_steps = abs(c1 - c) + abs(r1 - r)
        for _ in range(max_steps):
            if c != c1 and (r == r1 or t_max_x <= t_max_y):
                c += step_c
                t_max_x += t_delta_x
            elif r != r1:
                r += step_r
                t_max_y += t_delta_y
            else:
                break
            mask[r, c] = True


_MIN_SUB_CELL_FRACTION = 0.02
# Traces narrower than this many grid cells get width-true conductance scaling; wider traces
# rasterize to >= 4 rows, where the +-1 row discretization error is already small.
_WIDTH_SCALED_TRACE_CELLS = 4.0
_MAX_TRACE_FRACTION = 8.0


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


def _segments_intersect_boxes(
    ax: np.ndarray,
    ay: np.ndarray,
    bx: np.ndarray,
    by: np.ndarray,
    xmin: np.ndarray,
    ymin: np.ndarray,
    xmax: np.ndarray,
    ymax: np.ndarray,
) -> np.ndarray:
    """Vectorized exact closed-segment vs closed-box intersection (Liang-Barsky)."""
    dx_s = bx - ax
    dy_s = by - ay
    t0 = np.zeros_like(ax)
    t1 = np.ones_like(ax)
    ok = np.ones(len(ax), dtype=bool)
    zx = dx_s == 0.0
    if np.any(zx):
        ok &= ~zx | ((ax >= xmin) & (ax <= xmax))
    nzx = ~zx
    if np.any(nzx):
        inv = 1.0 / dx_s[nzx]
        tx1 = (xmin[nzx] - ax[nzx]) * inv
        tx2 = (xmax[nzx] - ax[nzx]) * inv
        t0[nzx] = np.maximum(t0[nzx], np.minimum(tx1, tx2))
        t1[nzx] = np.minimum(t1[nzx], np.maximum(tx1, tx2))
    zy = dy_s == 0.0
    if np.any(zy):
        ok &= ~zy | ((ay >= ymin) & (ay <= ymax))
    nzy = ~zy
    if np.any(nzy):
        inv = 1.0 / dy_s[nzy]
        ty1 = (ymin[nzy] - ay[nzy]) * inv
        ty2 = (ymax[nzy] - ay[nzy]) * inv
        t0[nzy] = np.maximum(t0[nzy], np.minimum(ty1, ty2))
        t1[nzy] = np.minimum(t1[nzy], np.maximum(ty1, ty2))
    return ok & (t0 <= t1 + 1.0e-12)


def _round_traces_intersect_boxes(
    ax: np.ndarray,
    ay: np.ndarray,
    bx: np.ndarray,
    by: np.ndarray,
    radius: np.ndarray,
    xmin: np.ndarray,
    ymin: np.ndarray,
    xmax: np.ndarray,
    ymax: np.ndarray,
) -> np.ndarray:
    """Exact distance^2(segment, box) <= radius^2 for non-intersecting segment/box pairs."""
    ex_a = np.maximum(0.0, np.maximum(xmin - ax, ax - xmax))
    ey_a = np.maximum(0.0, np.maximum(ymin - ay, ay - ymax))
    d2 = ex_a * ex_a + ey_a * ey_a
    ex_b = np.maximum(0.0, np.maximum(xmin - bx, bx - xmax))
    ey_b = np.maximum(0.0, np.maximum(ymin - by, by - ymax))
    np.minimum(d2, ex_b * ex_b + ey_b * ey_b, out=d2)
    vx = bx - ax
    vy = by - ay
    l2 = vx * vx + vy * vy
    safe_l2 = np.where(l2 > 0.0, l2, 1.0)
    for cx, cy in ((xmin, ymin), (xmax, ymin), (xmin, ymax), (xmax, ymax)):
        px = cx - ax
        py = cy - ay
        t = np.where(l2 > 0.0, np.clip((px * vx + py * vy) / safe_l2, 0.0, 1.0), 0.0)
        dxp = px - t * vx
        dyp = py - t * vy
        np.minimum(d2, dxp * dxp + dyp * dyp, out=d2)
    return d2 <= (radius + 1.0e-12) ** 2


def _rasterize_rects_and_disks_and_traces(
    rects: np.ndarray | None,
    disks: np.ndarray | None,
    round_traces: np.ndarray | None,
    mask: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
) -> None:
    """Exact vectorized lattice rasterizer for rects, disks, and round-capped traces."""
    ny, nx = mask.shape
    x0, y0 = float(x[0]) - 0.5 * dx, float(y[0]) - 0.5 * dy
    eps = 1.0e-9
    shrink = min(dx, dy) * 1.0e-4

    if rects is not None and len(rects):
        cx, cy, w, h = rects.T
        hw, hh = 0.5 * w, 0.5 * h
        r0 = np.clip(np.floor((cy - hh - y0) / dy).astype(np.intp) - 1, 0, ny)
        r1 = np.clip(np.ceil((cy + hh - y0) / dy).astype(np.intp) + 1, 0, ny)
        c0 = np.clip(np.floor((cx - hw - x0) / dx).astype(np.intp) - 1, 0, nx)
        c1 = np.clip(np.ceil((cx + hw - x0) / dx).astype(np.intp) + 1, 0, nx)
        for ids, rr, cc in window_cells(r0, r1, c0, c1):
            hit = (np.abs(x[cc] - cx[ids]) <= hw[ids] + eps) & (
                np.abs(y[rr] - cy[ids]) <= hh[ids] + eps
            )
            if np.any(hit):
                mask[rr[hit], cc[hit]] = True
        small = ((cx + hw) - (cx - hw) < 2.0 * dx) | ((cy + hh) - (cy - hh) < 2.0 * dy)
        if np.any(small):
            s_idx = np.flatnonzero(small)
            done = (r0[s_idx] >= r1[s_idx]) | (c0[s_idx] >= c1[s_idx])
            for margin in (shrink, -eps):
                active = np.flatnonzero(~done)
                if not len(active):
                    break
                a_idx = s_idx[active]
                mx = 0.5 * dx - margin
                my = 0.5 * dy - margin
                for p_ids, rr, cc in window_cells(r0[a_idx], r1[a_idx], c0[a_idx], c1[a_idx]):
                    g = a_idx[p_ids]
                    hit = (np.abs(x[cc] - cx[g]) <= hw[g] + mx) & (
                        np.abs(y[rr] - cy[g]) <= hh[g] + my
                    )
                    if np.any(hit):
                        mask[rr[hit], cc[hit]] = True
                        done[active[p_ids[hit]]] = True
            for g in s_idx[~done]:
                mask[int(np.argmin(np.abs(y - cy[g]))), int(np.argmin(np.abs(x - cx[g])))] = True

    if disks is not None and len(disks):
        cx, cy, rad = disks.T
        r0 = np.clip(np.floor((cy - rad - y0) / dy).astype(np.intp) - 1, 0, ny)
        r1 = np.clip(np.ceil((cy + rad - y0) / dy).astype(np.intp) + 1, 0, ny)
        c0 = np.clip(np.floor((cx - rad - x0) / dx).astype(np.intp) - 1, 0, nx)
        c1 = np.clip(np.ceil((cx + rad - x0) / dx).astype(np.intp) + 1, 0, nx)
        r2_eps = (rad + eps) ** 2
        for ids, rr, cc in window_cells(r0, r1, c0, c1):
            dxp = x[cc] - cx[ids]
            dyp = y[rr] - cy[ids]
            hit = (dxp * dxp + dyp * dyp) <= r2_eps[ids]
            if np.any(hit):
                mask[rr[hit], cc[hit]] = True
        small = ((cx + rad) - (cx - rad) < 2.0 * dx) | ((cy + rad) - (cy - rad) < 2.0 * dy)
        if np.any(small):
            s_idx = np.flatnonzero(small)
            done = (r0[s_idx] >= r1[s_idx]) | (c0[s_idx] >= c1[s_idx])
            r2 = rad * rad
            for margin in (shrink, -eps):
                active = np.flatnonzero(~done)
                if not len(active):
                    break
                a_idx = s_idx[active]
                mx = 0.5 * dx - margin
                my = 0.5 * dy - margin
                for p_ids, rr, cc in window_cells(r0[a_idx], r1[a_idx], c0[a_idx], c1[a_idx]):
                    g = a_idx[p_ids]
                    ex = np.maximum(0.0, np.abs(x[cc] - cx[g]) - mx)
                    ey = np.maximum(0.0, np.abs(y[rr] - cy[g]) - my)
                    hit = (ex * ex + ey * ey) <= r2[g]
                    if np.any(hit):
                        mask[rr[hit], cc[hit]] = True
                        done[active[p_ids[hit]]] = True
            for g in s_idx[~done]:
                mask[int(np.argmin(np.abs(y - cy[g]))), int(np.argmin(np.abs(x - cx[g])))] = True

    if round_traces is not None and len(round_traces):
        ax, ay, bx, by, width = round_traces.T
        rad = 0.5 * width
        r0 = np.clip(np.floor((np.minimum(ay, by) - rad - y0) / dy).astype(np.intp), 0, ny)
        r1 = np.clip(np.ceil((np.maximum(ay, by) + rad - y0) / dy).astype(np.intp) + 1, 0, ny)
        c0 = np.clip(np.floor((np.minimum(ax, bx) - rad - x0) / dx).astype(np.intp), 0, nx)
        c1 = np.clip(np.ceil((np.maximum(ax, bx) + rad - x0) / dx).astype(np.intp) + 1, 0, nx)
        vx = bx - ax
        vy = by - ay
        l2 = vx * vx + vy * vy
        safe_l2 = np.where(l2 > 0.0, l2, 1.0)
        r2_eps = (rad + eps) ** 2
        for ids, rr, cc in window_cells(r0, r1, c0, c1):
            px = x[cc] - ax[ids]
            py = y[rr] - ay[ids]
            t = np.where(
                l2[ids] > 0.0,
                np.clip((px * vx[ids] + py * vy[ids]) / safe_l2[ids], 0.0, 1.0),
                0.0,
            )
            dxp = px - t * vx[ids]
            dyp = py - t * vy[ids]
            hit = (dxp * dxp + dyp * dyp) <= r2_eps[ids]
            if np.any(hit):
                mask[rr[hit], cc[hit]] = True


def _narrow_trace_cover(
    narrow: Sequence[tuple[BaseGeometry, BaseGeometry, float, float, float]] | np.ndarray,
    mask: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
    *,
    cap_style: str = "round",
) -> np.ndarray:
    """Evaluate ragged DDA paths and their Manhattan bands in bounded batches.

    A trace may run exactly on a cell edge. Keep the scalar law's local origin,
    path length and per-trace hit count; deduplicate before counting shared cells.
    """
    ny, nx = mask.shape
    numeric_round = isinstance(narrow, np.ndarray) and narrow.ndim == 2 and narrow.shape[1] == 5
    if numeric_round:
        ax_all, ay_all, bx_all, by_all, widths = narrow.T
        sx = np.abs(bx_all - ax_all)
        sy = np.abs(by_all - ay_all)
        lengths = np.hypot(sx, sy)
        rad_all = 0.5 * widths
        x0, y0 = float(x[0]) - 0.5 * dx, float(y[0]) - 0.5 * dy
        ymin_t = np.minimum(ay_all, by_all) - rad_all - y0
        ymax_t = np.maximum(ay_all, by_all) + rad_all - y0
        xmin_t = np.minimum(ax_all, bx_all) - rad_all - x0
        xmax_t = np.maximum(ax_all, bx_all) + rad_all - x0
        r0 = np.clip(np.floor(ymin_t / dy).astype(np.intp) - 1, 0, ny)
        r1 = np.clip(np.ceil(ymax_t / dy).astype(np.intp) + 1, 0, ny)
        c0 = np.clip(np.floor(xmin_t / dx).astype(np.intp) - 1, 0, nx)
        c1 = np.clip(np.ceil(xmax_t / dx).astype(np.intp) + 1, 0, nx)
        windows = (r0, r1, c0, c1)
        outlines = None
        lines = None
    else:
        outlines, lines, sx, sy, widths = (np.asarray(a) for a in zip(*narrow, strict=True))
        lengths = np.fromiter(map(math.hypot, sx, sy), dtype=float, count=len(sx))
        windows = grid_windows(outlines, x, y, dx, dy)
        r0, r1, c0, c1 = windows
        coords_all = shapely.get_coordinates(lines).reshape(-1, 2, 2)
        ax_all = coords_all[:, 0, 0]
        ay_all = coords_all[:, 0, 1]
        bx_all = coords_all[:, 1, 0]
        by_all = coords_all[:, 1, 1]

    valid = (lengths > 1.0e-9) & (widths > 0) & (r0 < r1) & (c0 < c1)
    indices = np.flatnonzero(valid)
    cover = np.zeros(mask.shape, dtype=np.float64)
    off_line = np.zeros(mask.shape, dtype=bool)
    # The local box side lengths bound the number of centerline cells.
    group = np.cumsum((r1 - r0 + c1 - c0)[indices]) // 4096
    use_round_exact = numeric_round or cap_style == "round"
    for ids in np.split(indices, np.flatnonzero(np.diff(group)) + 1):
        if not len(ids):
            continue
        win = tuple(a[ids] for a in windows)
        endpoints = np.stack(
            (
                np.column_stack((ax_all[ids], ay_all[ids])),
                np.column_stack((bx_all[ids], by_all[ids])),
            ),
            axis=1,
        )
        paths = list(supercover_cells(endpoints, x, y, dx, dy, windows=win))
        tr, r, c = (np.concatenate(a) for a in zip(*paths, strict=True))
        n_path = np.bincount(tr, minlength=len(ids))
        bands = np.ceil(0.5 * widths[ids] / min(dx, dy)).astype(int) + 1
        band = int(bands.max())
        dr, dc = np.mgrid[-band : band + 1, -band : band + 1].reshape(2, -1)
        dist = abs(dr) + abs(dc)
        dr, dc, dist = dr[dist <= band], dc[dist <= band], dist[dist <= band]
        rr, cc = r[:, None] + dr, c[:, None] + dc
        row0, row1, col0, col1 = (a[tr, None] for a in win)
        pos, offset = np.nonzero(
            (dist <= bands[tr, None]) & (row0 <= rr) & (rr < row1) & (col0 <= cc) & (cc < col1)
        )
        rr, cc = rr[pos, offset], cc[pos, offset]
        live = mask[rr, cc]
        keys = np.unique(((tr[pos] * ny + rr) * nx + cc)[live])
        t, cell = np.divmod(keys, ny * nx)
        rr, cc = np.divmod(cell, nx)
        on = np.zeros(len(t), dtype=bool)
        touches = np.zeros(len(t), dtype=bool)
        hx = 0.5 * dx
        hy = 0.5 * dy
        for start in range(0, len(t), 32768):
            sl = slice(start, start + 32768)
            gx, gy = x[cc[sl]], y[rr[sl]]
            seg_i = ids[t[sl]]
            bxmin, bxmax = gx - hx, gx + hx
            bymin, bymax = gy - hy, gy + hy
            on[sl] = _segments_intersect_boxes(
                ax_all[seg_i],
                ay_all[seg_i],
                bx_all[seg_i],
                by_all[seg_i],
                bxmin,
                bymin,
                bxmax,
                bymax,
            )
            side = ~on[sl]
            if np.any(side):
                if use_round_exact:
                    si = seg_i[side]
                    touches[sl][side] = _round_traces_intersect_boxes(
                        ax_all[si],
                        ay_all[si],
                        bx_all[si],
                        by_all[si],
                        0.5 * widths[si],
                        bxmin[side],
                        bymin[side],
                        bxmax[side],
                        bymax[side],
                    )
                else:
                    boxes = shapely.box(bxmin[side], bymin[side], bxmax[side], bymax[side])
                    touches[sl][side] = shapely.intersects(outlines[seg_i[side]], boxes)
        n_hit = np.bincount(t[on], minlength=len(ids))
        scale = (widths[ids] / lengths[ids]) * (sx[ids] / dy + sy[ids] / dx)
        scale *= np.minimum(1.0, n_path / np.maximum(1, n_hit))
        np.maximum.at(cover, (rr[on], cc[on]), scale[t[on]])
        touches &= n_hit[t] > 0
        off_line[rr[touches], cc[touches]] = True
    cover[off_line & (cover <= 0)] = _MIN_SUB_CELL_FRACTION
    return cover


def _sub_cell_copper_fraction(
    copper_mask: np.ndarray,
    layer_narrow_traces: Sequence[Any],
    layer_wide_parts: Sequence[Sequence[BaseGeometry]],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    cap_style: str = "round",
) -> np.ndarray | None:
    """Per-cell conductance factor that makes trace conductance true to the copper width.

    A trace rasterizes to whole cells, so uncorrected a 0.15 mm trace on a 0.5 mm grid conducts
    like a 0.5 mm strip (and widening it changes nothing), while a 0.6 mm trace may cover two
    rows and conduct like 1.0 mm. The cells on each trace's centreline carry the trace's true
    conductance, other cells touched only by the trace get a negligible factor::

        f = (w / h) * ((|dx| + |dy|) / L) * (n_path / n_hit)

    ``(|dx| + |dy|) / L`` compensates the longer 4-connected staircase of diagonal traces and
    ``n_path / n_hit`` splits the conductance when the centreline runs exactly along a cell
    boundary and two rows carry it. ``f`` may exceed 1 for traces wider than one cell. Cells
    whose centre lies in wide copper (pours, pads, very wide traces) keep at least 1.0, and
    cells partially covered by wide copper keep at least its area fraction.

    Each entry of `layer_narrow_traces` is ``(outline, centreline, |dx|, |dy|, width)`` in mm
    or a numeric ``(S, 5)`` array ``[x0, y0, x1, y1, width]`` for round-capped traces.
    """
    x, y = x_coords_mm, y_coords_mm
    dx, dy = dx_mm, dy_mm
    frac = np.ones(copper_mask.shape, dtype=np.float64)

    def correct(i: int) -> bool:
        cover = _narrow_trace_cover(
            layer_narrow_traces[i], copper_mask[i], x, y, dx, dy, cap_style=cap_style
        )
        rr, cc = np.nonzero(cover > 0)
        if not len(rr):
            return False
        wide = [g for g in layer_wide_parts[i] if not g.is_empty]
        if wide:
            index = LayerSpatialIndex(wide)
            # Center hits keep full conductance. Pay for polygon overlays only
            # at partially covered edges, not over entire ground planes.
            for start in range(0, len(rr), 16384):
                r, c = rr[start : start + 16384], cc[start : start + 16384]
                gx, gy = x[c], y[r]
                full = index.intersects(shapely.points(gx, gy))
                share = full.astype(float)
                edge = np.flatnonzero(~full)
                gx, gy = gx[edge], gy[edge]
                boxes = shapely.box(gx - dx / 2, gy - dy / 2, gx + dx / 2, gy + dy / 2)
                cell, part = index.query(boxes, "intersects")
                if len(cell):
                    areas = shapely.area(
                        shapely.intersection(boxes[cell], index.geometries[part])
                    ) / (dx * dy)
                    np.add.at(share, edge[cell], areas)
                cover[r, c] = np.maximum(cover[r, c], np.minimum(share, 1.0))
        frac[i, rr, cc] = np.clip(cover[rr, cc], _MIN_SUB_CELL_FRACTION, _MAX_TRACE_FRACTION)
        return True

    active = [i for i, group in enumerate(layer_narrow_traces) if len(group)]
    changed = geometry_map(correct, active, parallel=sum(map(len, layer_narrow_traces)) >= 64)
    return frac if any(changed) else None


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


def _rasterize_geometry(
    geom: BaseGeometry,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    fallback_nearest: bool = False,
) -> np.ndarray:
    """Fast vectorized rasterization preserving both large pours and sub-cell features."""
    ny = len(y_coords_mm)
    nx = len(x_coords_mm)
    mask = np.zeros((ny, nx), dtype=bool)
    if geom.is_empty:
        return mask

    minx, miny, maxx, maxy = geom.bounds
    eps = 1.0e-9
    x_origin = float(x_coords_mm[0]) - 0.5 * dx_mm
    y_origin = float(y_coords_mm[0]) - 0.5 * dy_mm
    c0 = max(0, int(math.floor((minx - x_origin) / dx_mm)) - 1)
    c1 = min(nx, int(math.ceil((maxx - x_origin) / dx_mm)) + 1)
    r0 = max(0, int(math.floor((miny - y_origin) / dy_mm)) - 1)
    r1 = min(ny, int(math.ceil((maxy - y_origin) / dy_mm)) + 1)
    if c0 >= c1 or r0 >= r1:
        return mask

    xs_sub = x_coords_mm[c0:c1]
    ys_sub = y_coords_mm[r0:r1]
    xx, yy = np.meshgrid(xs_sub, ys_sub)

    if geom.area > 0.0:
        buffered = geom.buffer(eps)
        mask[r0:r1, c0:c1] |= shapely.contains_xy(buffered, xx, yy)

    small_x = 2.0 * dx_mm
    small_y = 2.0 * dy_mm
    min_h = min(dx_mm, dy_mm)
    for part in _iter_geom_parts(geom):
        p_minx, p_miny, p_maxx, p_maxy = part.bounds
        pw = p_maxx - p_minx
        ph = p_maxy - p_miny
        p_area = part.area
        is_narrow_or_small = (
            p_area == 0.0
            or pw < small_x
            or ph < small_y
            or p_area < (2.0 * min_h * (1.0 - 1.0e-9)) * max(pw, ph)
        )
        if is_narrow_or_small:
            _rasterize_part_boxes(
                part,
                mask,
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
                fallback_nearest=fallback_nearest,
            )

    if not np.any(mask) and fallback_nearest:
        pt = geom.representative_point()
        c_near = int(np.clip(np.argmin(np.abs(x_coords_mm - pt.x)), 0, nx - 1))
        r_near = int(np.clip(np.argmin(np.abs(y_coords_mm - pt.y)), 0, ny - 1))
        mask[r_near, c_near] = True
    return mask


def _terminal_to_mask(
    region: Any,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
) -> np.ndarray:
    ny = len(y_coords_mm)
    nx = len(x_coords_mm)
    if isinstance(region, np.ndarray):
        arr = np.asarray(region, dtype=bool)
        if arr.shape != (ny, nx):
            raise ValueError(f"Terminal mask shape {arr.shape} does not match grid {(ny, nx)}.")
        return arr
    if isinstance(region, BaseGeometry):
        return _rasterize_geometry(
            region, x_coords_mm, y_coords_mm, dx_mm, dy_mm, fallback_nearest=True
        )
    if (
        isinstance(region, tuple)
        and len(region) == 2
        and all(isinstance(v, (int, float)) for v in region)
    ):
        pt = Point(float(region[0]), float(region[1]))
        return _rasterize_geometry(
            pt, x_coords_mm, y_coords_mm, dx_mm, dy_mm, fallback_nearest=True
        )
    if (
        isinstance(region, tuple)
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, w, h = (float(v) for v in region)
        geom = (
            box(cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h)
            if (w > 0.0 and h > 0.0)
            else Point(cx, cy)
        )
        return _rasterize_geometry(
            geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm, fallback_nearest=True
        )
    if isinstance(region, Sequence) and len(region) >= 3:
        return _rasterize_geometry(
            _extract_polygonal(Polygon(region)),
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            fallback_nearest=True,
        )
    raise TypeError(f"Unsupported terminal region type: {type(region)!r}")


def _board_layer_z_positions_mm(
    board: BoardGeometry,
    default_board_thickness_mm: float = 1.6,
) -> dict[str, float]:
    """Compute copper layer Z center coordinates (mm) from BoardGeometry stackup."""
    from eprjphys.core.ir import copper_layer_z_mm

    return copper_layer_z_mm(board, default_board_thickness_mm)


def _polygon_cell_areas(
    copper: BaseGeometry,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
    *,
    perimeter_mm: np.ndarray | None = None,
) -> np.ndarray:
    """Integrate polygon coverage in grid units using Green's theorem.

    Each directed edge contributes -integral(y dx) for a CCW exterior. Split at
    grid lines so the integral is a trapezoid in one cell plus a constant strip
    in every row below it. One reverse prefix sum accumulates those strips.
    This avoids a GEOS intersection per cell and preserves sub-pitch features.
    """
    ny, nx = len(y), len(x)
    area = np.zeros((ny, nx))
    if copper.is_empty or not nx or not ny:
        return area
    rings, parents = shapely.get_rings(shapely.get_parts(copper), return_index=True)
    exterior = np.r_[True, parents[1:] != parents[:-1]]
    sign = np.where(shapely.is_ccw(rings) == exterior, 1.0, -1.0)
    points, ids = shapely.get_coordinates(rings, return_index=True)
    points -= (x[0], y[0])
    points /= (dx, dy)
    points += 0.5
    # Vertical edges contribute only when integrating sidewall length.
    same_ring = ids[1:] == ids[:-1]
    if perimeter_mm is None:
        same_ring &= points[1:, 0] != points[:-1, 0]
    edges = np.flatnonzero(same_ring)
    strips = np.zeros_like(area)
    for start in range(0, len(edges), 65536):
        check_solver_cancelled()
        e = edges[start : start + 65536]
        p = points[e]
        q = points[e + 1]
        delta = q - p
        sources = [np.arange(len(e))]
        params = [np.zeros(len(e))]
        for axis, limit in enumerate((nx, ny)):
            lo = np.minimum(p[:, axis], q[:, axis])
            hi = np.maximum(p[:, axis], q[:, axis])
            first = np.clip(np.floor(lo) + 1, 0, limit + 1).astype(np.intp)
            stop = np.clip(np.ceil(hi), 0, limit + 1).astype(np.intp)
            count = np.maximum(stop - first, 0)
            idx = np.repeat(sources[0], count)
            line = first[idx] + np.arange(len(idx)) - (np.cumsum(count) - count)[idx]
            sources.append(idx)
            params.append((line - p[idx, axis]) / delta[idx, axis])
        source, t = np.concatenate(sources), np.concatenate(params)
        order = np.lexsort((t, source))
        source, t = source[order], t[order]
        end = np.r_[t[1:], 1.0]
        end[:-1][source[:-1] != source[1:]] = 1.0
        mid = p[source] + (0.5 * (t + end))[:, None] * delta[source]
        if perimeter_mm is not None:
            # A segment lying on a grid line belongs to the material on
            # the inner side. Exterior and hole rings have opposite normals.
            vec = delta[source]
            orientation = sign[ids[e[source]]]
            length = (end - t) * np.hypot(dx * vec[:, 0], dy * vec[:, 1])
            c = np.floor(mid[:, 0] - 1e-9 * orientation * np.sign(vec[:, 1])).astype(np.intp)
            r = np.floor(mid[:, 1] + 1e-9 * orientation * np.sign(vec[:, 0])).astype(np.intp)
            keep = (r >= 0) & (r < ny) & (c >= 0) & (c < nx)
            np.add.at(perimeter_mm, (r[keep], c[keep]), length[keep])
        inside = (mid[:, 0] >= 0) & (mid[:, 0] < nx) & (mid[:, 1] > 0)
        col = mid[inside, 0].astype(np.intp)
        height = np.minimum(mid[inside, 1], ny)
        row = np.ceil(height).astype(np.intp) - 1
        width = ((t - end) * delta[source, 0] * sign[ids[e[source]]])[inside]
        np.add.at(area, (row, col), width * (height - row))
        above = row > 0
        np.add.at(strips, (row[above] - 1, col[above]), width[above])
    np.cumsum(strips[::-1], axis=0, out=strips[::-1])
    area += strips
    return np.clip(area, 0.0, 1.0, out=area)


@dataclass(slots=True)
class _FoilLayer:
    """Build the geometry-dependent graph once per cached board lattice."""

    polygon: BaseGeometry
    x: np.ndarray
    y: np.ndarray
    dx: float
    dy: float
    graph: _FoilGraph | None = None
    lock: Any = field(default_factory=Lock)

    def discretize(self, area, x, y, dx, dy) -> _FoilGraph:
        if (
            self.dx != dx
            or self.dy != dy
            or not np.array_equal(self.x, x)
            or not np.array_equal(self.y, y)
        ):
            raise ValueError("Physical copper and thermal lattices must coincide.")
        with self.lock:
            if self.graph is None:
                self.graph = _foil_graph(self.polygon, area, x, y, dx, dy)
            return self.graph


class _BoardCopperFill(np.ndarray):
    """Area raster whose direct layer views retain the underlying physical foil."""

    foils: list[_FoilLayer]
    copper_geometry: _FoilLayer

    def __getitem__(self, key):
        view = super().__getitem__(key)
        if (
            self.ndim == 3
            and isinstance(key, (int, np.integer))
            and hasattr(self, "foils")
            and isinstance(view, _BoardCopperFill)
        ):
            view.copper_geometry = self.foils[key]
        return view


@dataclass(frozen=True)
class _FoilGraph:
    """Positive finite-volume branches. Secondary nodes follow the regular cell IDs."""

    u: np.ndarray
    v: np.ndarray
    width_over_pitch: np.ndarray
    secondary_cells: np.ndarray
    substrate_factor: np.ndarray
    secondary_parts: np.ndarray
    primary_parts: np.ndarray


def _foil_window_operands(g, windows, ids):
    """Restrict overlays to component/cell pairs, keeping GEOS component order."""
    if isinstance(g, MultiPolygon) and len(windows) >= 4 and 4 <= len(g.geoms) <= 4096:
        parts = shapely.get_parts(g)
        cells, indices = shapely.STRtree(parts).query(windows)
        # Keep the ordinary overlay for dense overlapping envelopes. A valid
        # MultiPolygon has disjoint interiors, so sparse hits can be clipped
        # independently. Stable ordering matters for equal-area copper islands.
        if len(cells) <= 4 * len(windows):
            order = np.lexsort((indices, cells))
            owners = cells[order]
            return parts[indices[order]], windows[owners], ids[owners]
    return g, windows, ids


def _foil_graph(
    geom: BaseGeometry, area: np.ndarray, x: np.ndarray, y: np.ndarray, dx: float, dy: float
) -> _FoilGraph:
    """Retain actual face openings and separate disconnected foil in the same cell."""
    ny, nx = area.shape
    full = area > 1 - 1e-12
    partial = (area > 1e-12) & ~full
    x_edges = x[0] + (np.arange(nx + 1) - 0.5) * dx
    y_edges = y[0] + (np.arange(ny + 1) - 0.5) * dy
    pieces = []
    cells = []
    # Thermal foil only. GEOS' rectangle clipper is fast but can return
    # invalid rings at tangencies. Validate against independent Green's
    # theorem cell areas and keep exact overlay for questionable cells.
    clip_rect = getattr(getattr(shapely, "lib", None), "clip_by_rect", None)
    fast_clip = area.size >= 4096 and clip_rect is not None

    def boxes(ids):
        r, c = np.divmod(ids, nx)
        return shapely.box(x_edges[c], y_edges[r], x_edges[c + 1], y_edges[r + 1])

    # Only boundary cells need clipping. Bisect before intersecting arrays of
    # boxes, avoiding repeated scans of large planes with thousands of holes.
    def clip(g, r0, r1, c0, c1):
        mask = partial[r0:r1, c0:c1]
        if not mask.any():
            return
        check_solver_cancelled()
        n_partial = int(np.count_nonzero(mask)) if fast_clip else 0
        if fast_clip and (mask.size <= 256 or n_partial <= 32):
            r, c = np.nonzero(mask)
            r += r0
            c += c0
            ids = r * nx + c
            try:
                clipped = clip_rect(g, x_edges[c], y_edges[r], x_edges[c + 1], y_edges[r + 1])
                ok = shapely.is_valid(clipped) & (
                    np.abs(shapely.area(clipped) / (dx * dy) - area[r, c]) < 1e-10
                )
                if ok.any():
                    parts, owner = shapely.get_parts(clipped[ok], return_index=True)
                    keep = shapely.area(parts) > dx * dy * 1e-12
                    cells.append(ids[ok][owner[keep]])
                    pieces.append(parts[keep])
                    ids = ids[~ok]
                    if not len(ids):
                        return
            except (shapely.errors.GEOSException, TypeError):
                pass
        elif fast_clip or mask.size > 256:
            if r1 - r0 > c1 - c0:
                h = (r0 + r1) // 2
                halves = ((r0, h, c0, c1), (h, r1, c0, c1))
            else:
                h = (c0 + c1) // 2
                halves = ((r0, r1, c0, h), (r0, r1, h, c1))
            xmin, ymin, xmax, ymax = g.bounds
            for a, b, c, d in halves:
                if not partial[a:b, c:d].any():
                    continue
                left, bottom, right, top = x_edges[c], y_edges[a], x_edges[d], y_edges[b]
                if xmax <= left or xmin >= right or ymax <= bottom or ymin >= top:
                    continue
                # Skipping an overlay can rotate the first vertex of each
                # ring. Keep the original order for split cells: their exact
                # centroids enter substrate coupling. Rectangles cannot split.
                if (
                    left <= xmin
                    and bottom <= ymin
                    and right >= xmax
                    and top >= ymax
                    and isinstance(g, Polygon)
                    and shapely.get_num_coordinates(g) == 5
                    and g.equals(g.envelope)
                ):
                    child = g
                else:
                    if fast_clip:
                        # Intermediate rectangles serve only as a spatial
                        # index. Check the final cell's topology and area,
                        # not each ancestor with thousands of drill rings.
                        try:
                            child = clip_rect(g, left, bottom, right, top)
                        except (shapely.errors.GEOSException, TypeError):
                            child = None
                        if child is None or child.is_empty:
                            child = geom.intersection(box(left, bottom, right, top))
                    else:
                        window = box(left, bottom, right, top)
                        if (
                            xmin <= left
                            and ymin <= bottom
                            and xmax >= right
                            and ymax >= top
                            and g.covers(window)
                        ):
                            child = window
                        else:
                            child = g.intersection(window)
                clip(child, a, b, c, d)
            return
        else:
            r, c = np.nonzero(mask)
            ids = (r + r0) * nx + c + c0
        if fast_clip and not g.is_valid:
            g = geom.intersection(box(x_edges[c0], y_edges[r0], x_edges[c1], y_edges[r1]))
        local, windows, ids = _foil_window_operands(g, boxes(ids), ids)
        parts, owner = shapely.get_parts(shapely.intersection(local, windows), return_index=True)
        # Geometry collections can contain a MultiPolygon and tangential lines.
        parts, nested = shapely.get_parts(parts, return_index=True)
        keep = shapely.area(parts) > dx * dy * 1e-12
        cells.append(ids[owner[nested[keep]]])
        pieces.append(parts[keep])

    clip(geom, 0, ny, 0, nx)
    cell = np.concatenate(cells) if cells else np.empty(0, dtype=np.intp)
    parts = np.concatenate(pieces) if pieces else np.empty(0, dtype=object)
    sizes = shapely.area(parts)
    order = np.lexsort((-sizes, cell))
    cell, parts, sizes = cell[order], parts[order], sizes[order]
    first = np.searchsorted(cell, cell)
    extra = first != np.arange(len(cell))
    nodes = cell.copy()
    nodes[extra] = area.size + np.arange(extra.sum())
    # Approximate in-cell substrate spreading between disjoint fragments by a
    # dielectric strip of equivalent square width over centroid separation.
    if np.any(extra):
        extra_idx = np.flatnonzero(extra)
        first_idx = first[extra_idx]
        uniq_needed, inv_needed = np.unique(
            np.concatenate((extra_idx, first_idx)), return_inverse=True
        )
        sub_centers = shapely.centroid(parts[uniq_needed])
        n_ex = len(extra_idx)
        distance = shapely.distance(sub_centers[inv_needed[:n_ex]], sub_centers[inv_needed[n_ex:]])
        width = np.sqrt(sizes[extra_idx])
        substrate = width / np.maximum(distance, width)
    else:
        substrate = np.empty(0, dtype=np.float64)

    # Clipped parts can only meet along a common cell face. Extract exact
    # boundary segments once instead of overlaying two polygons for every
    # neighbour. Keep all disjoint openings (including holes and split cells).
    rings, part_ids = shapely.get_rings(parts, return_index=True)
    vertices, ring_ids = shapely.get_coordinates(rings, return_index=True)
    edge = np.flatnonzero(ring_ids[:-1] == ring_ids[1:])
    owner = part_ids[ring_ids[edge]]

    def face_intervals(axis, direction):
        normal = vertices[:, axis]
        tangent = vertices[:, 1 - axis]
        pos = cell % nx if axis == 0 else cell // nx
        face = (x_edges if axis == 0 else y_edges)[pos + (direction > 0)]
        aligned = (normal[edge] == face[owner]) & (normal[edge + 1] == face[owner])
        starts = edge[aligned]
        ids = owner[aligned]
        a, b = tangent[starts], tangent[starts + 1]
        lo, hi = np.minimum(a, b), np.maximum(a, b)
        widths = np.bincount(ids, weights=hi - lo, minlength=len(cell))
        counts = np.bincount(ids, minlength=len(cell))
        # Most fragments have a single interval. Preserve the exact GEOS
        # intersection for multi-interval pairs instead of spanning any gaps.
        bounds = np.zeros((len(cell), 2))
        bounds[ids, 0], bounds[ids, 1] = lo, hi
        return widths, counts, bounds

    uu, vv, factors = [], [], []
    for axis, step, pitch, span in ((0, 1, dx, dy), (1, nx, dy, dx)):
        check_solver_cancelled()
        faces = {side: face_intervals(axis, side) for side in (-1, 1)}
        regular = np.zeros_like(full)
        if axis == 0:
            regular[:, :-1] = full[:, :-1] & full[:, 1:]
        else:
            regular[:-1, :] = full[:-1, :] & full[1:, :]
        u = np.flatnonzero(regular)
        uu.append(u)
        vv.append(u + step)
        factors.append(np.full(len(u), span / pitch))
        for direction in (-1, 1):
            other = cell + direction * step
            valid = (other >= 0) & (other < area.size)
            if axis == 0:
                valid &= cell // nx == other // nx
            source = np.flatnonzero(valid)
            target = other[source]
            solid = full.ravel()[target]
            i = source[solid]
            j = target[solid]
            # Use the same edge coordinates for both boxes, even at non-binary pitches.
            length = faces[direction][0][i]
            hit = length > 0
            uu.append(nodes[i[hit]])
            vv.append(j[hit])
            factors.append(length[hit] / pitch)
            if direction < 0:
                continue
            # Match *all* pairs at a split face. Point contacts have no cross-section.
            lo = np.searchsorted(cell, target)
            count = np.searchsorted(cell, target, side="right") - lo
            indices = np.repeat(np.arange(len(target)), count)
            i = source[indices]
            j = lo[indices] + np.arange(len(i)) - (np.cumsum(count) - count)[indices]
            _, left_count, left = faces[1]
            _, right_count, right = faces[-1]
            length = np.minimum(left[i, 1], right[j, 1]) - np.maximum(left[i, 0], right[j, 0])
            complex_face = (left_count[i] > 1) | (right_count[j] > 1)
            if complex_face.any():
                length[complex_face] = shapely.length(
                    shapely.intersection(parts[i[complex_face]], parts[j[complex_face]])
                )
            hit = length > 0
            uu.append(nodes[i[hit]])
            vv.append(nodes[j[hit]])
            factors.append(length[hit] / pitch)
    return _FoilGraph(
        np.concatenate(uu),
        np.concatenate(vv),
        np.concatenate(factors),
        cell[extra],
        substrate,
        parts[extra],
        parts[first[extra]],
    )


def _union_and_cut_drills(
    shapes_list: Sequence[BaseGeometry],
    drills_list: Sequence[BaseGeometry],
    preunioned_holes: BaseGeometry | None = None,
) -> BaseGeometry:
    """Component-partitioned copper union and localized hole subtraction.

    Disjoint traces/pads never enter a board-wide topological sweep against a
    perforated reference plane, and non-intersecting interior rings of large
    reference pours are temporarily detached during local boolean overlays.
    """
    items_arr = np.asarray(shapes_list, dtype=object)
    items_arr = items_arr[~(shapely.is_missing(items_arr) | shapely.is_empty(items_arr))]
    items = items_arr.tolist()
    if not items:
        return Polygon()
    if len(items) == 1:
        copper: BaseGeometry = items[0]
    else:
        n = len(items)
        n_coords = shapely.get_num_coordinates(items_arr)
        if n <= 16 and int(n_coords.max()) <= 256:
            copper = shapely.union_all(items_arr)
        else:
            tree = shapely.STRtree(items_arr)
            ia, ib = tree.query(items_arr)
            pair_mask = ia < ib
            u_arr, v_arr = ia[pair_mask], ib[pair_mask]
            parent = list(range(n))

            def _find(x: int) -> int:
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            if len(u_arr):
                swap = n_coords[u_arr] < n_coords[v_arr]
                a_idx = np.where(swap, v_arr, u_arr)
                b_idx = np.where(swap, u_arr, v_arr)
                for big_i in np.unique(a_idx[n_coords[a_idx] > 256]).tolist():
                    # Private WKB clone so concurrent layer threads never share GEOS prepared state.
                    items[big_i] = shapely.from_wkb(shapely.to_wkb(items[big_i]))
                    items_arr[big_i] = items[big_i]
                    shapely.prepare(items[big_i])
                hits = shapely.intersects(items_arr[a_idx], items_arr[b_idx])
                for u, v in zip(a_idx[hits].tolist(), b_idx[hits].tolist(), strict=True):
                    ru, rv = _find(u), _find(v)
                    if ru != rv:
                        parent[rv] = ru

            comps: dict[int, list[BaseGeometry]] = {}
            for idx in range(n):
                comps.setdefault(_find(idx), []).append(items[idx])

            polys: list[Polygon] = []
            other: list[BaseGeometry] = []
            for group in comps.values():
                if len(group) == 1:
                    merged = group[0]
                    if isinstance(merged, Polygon):
                        polys.append(merged)
                        continue
                else:
                    big_idx = -1
                    hole_counts = shapely.get_num_interior_rings(group)
                    if hole_counts.max() >= 32:
                        big_idx = int(hole_counts.argmax())
                    if big_idx >= 0 and int(shapely.get_num_coordinates(group[big_idx])) >= 1024:
                        big = group[big_idx]
                        rest = [gg for gi, gg in enumerate(group) if gi != big_idx]
                        rest_u = (
                            shapely.from_wkb(shapely.to_wkb(rest[0]))
                            if len(rest) == 1
                            else shapely.union_all(rest)
                        )
                        shapely.prepare(rest_u)
                        h_rings = shapely.get_rings(big)[1:]
                        h_polys = shapely.polygons(h_rings)
                        _, cand_hi = shapely.STRtree(h_polys).query(shapely.get_parts(rest_u))
                        cand_mask = np.zeros(len(h_rings), dtype=bool)
                        if len(cand_hi):
                            cand_u = np.unique(cand_hi)
                            cand_mask[cand_u] = shapely.intersects(rest_u, h_polys[cand_u])
                        if int(np.count_nonzero(~cand_mask)) >= 16:
                            hit_holes = [h_rings[k] for k in np.flatnonzero(cand_mask).tolist()]
                            disjoint_holes = [
                                h_rings[k] for k in np.flatnonzero(~cand_mask).tolist()
                            ]
                            slim_big = Polygon(big.exterior, hit_holes)
                            merged_slim = slim_big.union(rest_u)
                            if isinstance(merged_slim, Polygon):
                                merged = Polygon(
                                    merged_slim.exterior,
                                    [*merged_slim.interiors, *disjoint_holes],
                                )
                            else:
                                merged = big.union(rest_u)
                        else:
                            merged = big.union(rest_u)
                    else:
                        merged = shapely.union_all(group)
                if isinstance(merged, Polygon) and not merged.is_empty:
                    polys.append(merged)
                    continue
                for part in shapely.get_parts(merged):
                    if part.is_empty:
                        continue
                    if isinstance(part, Polygon):
                        polys.append(part)
                    else:
                        other.append(part)
            if other:
                copper = shapely.union_all([*polys, *other])
            elif not polys:
                copper = Polygon()
            elif len(polys) == 1:
                copper = polys[0]
            else:
                copper = shapely.multipolygons(polys)

    if drills_list and not copper.is_empty:
        drills_arr = np.asarray(drills_list, dtype=object)
        drills_arr = drills_arr[~shapely.is_empty(drills_arr)]
        if len(drills_arr):
            parts = shapely.get_parts(copper)
            if len(parts) == 1 and not (
                isinstance(parts[0], Polygon)
                and len(parts[0].interiors) >= 32
                and int(shapely.get_num_coordinates(parts[0])) >= 1024
            ):
                holes_u = (
                    preunioned_holes
                    if preunioned_holes is not None
                    else shapely.union_all(drills_arr)
                )
                return copper.difference(holes_u)
            p_tree = shapely.STRtree(parts)
            d_idx, p_idx = p_tree.query(drills_arr)
            if len(d_idx):
                order = np.lexsort((d_idx, p_idx))
                p_sorted = p_idx[order]
                d_sorted = d_idx[order]
                uniq_p, first_p, counts_p = np.unique(
                    p_sorted, return_index=True, return_counts=True
                )
                # Most isolated via lands have just one candidate bore. Do
                # these independent differences in bulk, retaining the full
                # overlay for lands that can be touched by multiple drills.
                new_parts = parts.copy()
                single = counts_p == 1
                if np.any(single):
                    lands = uniq_p[single]
                    holes = drills_arr[d_sorted[first_p[single]]]
                    hits = shapely.intersects(parts[lands], holes)
                    new_parts[lands[hits]] = shapely.difference(parts[lands[hits]], holes[hits])
                multi = ~single
                for up, fp, cp in zip(
                    uniq_p[multi].tolist(),
                    first_p[multi].tolist(),
                    counts_p[multi].tolist(),
                    strict=True,
                ):
                    part = shapely.from_wkb(shapely.to_wkb(parts[up]))
                    sub_drills = drills_arr[d_sorted[fp : fp + cp]]
                    shapely.prepare(part)
                    sub_drills = sub_drills[shapely.intersects(part, sub_drills)]
                    if not len(sub_drills):
                        continue
                    cutter = (
                        shapely.from_wkb(shapely.to_wkb(sub_drills[0]))
                        if len(sub_drills) == 1
                        else shapely.union_all(sub_drills)
                    )
                    if (
                        isinstance(part, Polygon)
                        and len(part.interiors) >= 32
                        and int(shapely.get_num_coordinates(part)) >= 1024
                    ):
                        shapely.prepare(cutter)
                        h_rings = shapely.get_rings(part)[1:]
                        h_polys = shapely.polygons(h_rings)
                        _, cand_hi = shapely.STRtree(h_polys).query(shapely.get_parts(cutter))
                        cand_mask = np.zeros(len(h_rings), dtype=bool)
                        if len(cand_hi):
                            cand_u = np.unique(cand_hi)
                            cand_mask[cand_u] = shapely.intersects(cutter, h_polys[cand_u])
                        if int(np.count_nonzero(~cand_mask)) >= 16:
                            disjoint_idx = np.flatnonzero(~cand_mask)
                            if len(disjoint_idx):
                                inside_cutter = shapely.covers(
                                    cutter, shapely.point_on_surface(h_polys[disjoint_idx])
                                )
                                keep_disjoint = disjoint_idx[~inside_cutter]
                            else:
                                keep_disjoint = disjoint_idx
                            hit_holes = [h_rings[k] for k in np.flatnonzero(cand_mask).tolist()]
                            disjoint_holes = [h_rings[k] for k in keep_disjoint.tolist()]
                            slim_part = Polygon(part.exterior, hit_holes)
                            diff_slim = slim_part.difference(cutter)
                            if isinstance(diff_slim, Polygon):
                                new_parts[up] = Polygon(
                                    diff_slim.exterior,
                                    [*diff_slim.interiors, *disjoint_holes],
                                )
                                continue
                    new_parts[up] = part.difference(cutter)
                sub_parts = shapely.get_parts(new_parts)
                out_polys = sub_parts[
                    (shapely.get_type_id(sub_parts) == shapely.GeometryType.POLYGON)
                    & ~shapely.is_empty(sub_parts)
                ]
                copper = (
                    Polygon()
                    if not len(out_polys)
                    else (out_polys[0] if len(out_polys) == 1 else shapely.multipolygons(out_polys))
                )
    return copper


def _rasterize_board_copper_fill(
    board: BoardGeometry,
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    solved_copper: Mapping[str, DcIr25DResult] | None = None,
    *,
    _poly_cache: Callable[[CopperPolygon], BaseGeometry] | None = None,
) -> np.ndarray:
    """Physical copper area per cell, independent of the electrically excited nets."""
    for result in (solved_copper or {}).values():
        if (
            result.layer_names != layer_names
            or result.dx_mm != dx_mm
            or result.dy_mm != dy_mm
            or not np.array_equal(result.x_coords_mm, x_coords_mm)
            or not np.array_equal(result.y_coords_mm, y_coords_mm)
        ):
            raise ValueError("Thermal and electrical lattices must coincide.")

    positions = {name: i for i, name in enumerate(layer_names)}
    layers = range(len(layer_names))
    shapes: list[list[BaseGeometry]] = [[] for _ in layers]
    drills: list[list[BaseGeometry]] = [[] for _ in layers]
    traces: list[list[Any]] = [[] for _ in layers]
    poured = set()
    to_poly = _poly_cache or _to_polygon_geom
    # Deduplicate identical inner reference plane polygons via WKB for private GEOS instances.
    local_twin_polys: dict[tuple, list[tuple[CopperPolygon, bytes]]] = {}
    for poly in board.polygons:
        if poly.layer in positions:
            poured.add((poly.net, poly.layer))
            if _poly_cache is not None:
                geom_p = _poly_cache(poly)
            elif len(poly.holes_mm) >= 16 and len(poly.exterior_mm) >= 3:
                sig = (
                    len(poly.exterior_mm),
                    len(poly.holes_mm),
                    poly.exterior_mm[0],
                    poly.holes_mm[0][0] if poly.holes_mm[0] else None,
                )
                geom_p = None
                for prev_cp, prev_wkb in local_twin_polys.get(sig, ()):
                    if (
                        prev_cp.exterior_mm == poly.exterior_mm
                        and prev_cp.holes_mm == poly.holes_mm
                    ):
                        geom_p = shapely.from_wkb(prev_wkb)
                        break
                if geom_p is None:
                    geom_p = _to_polygon_geom(poly)
                    local_twin_polys.setdefault(sig, []).append((poly, shapely.to_wkb(geom_p)))
            else:
                geom_p = _to_polygon_geom(poly)
            shapes[positions[poly.layer]].append(geom_p)
    for pour in getattr(board, "pours", ()) or ():
        if pour.layer in positions and (pour.net, pour.layer) not in poured:
            shapes[positions[pour.layer]].append(_to_polygon_geom(pour.exterior_mm))
    for tr in board.traces:
        if tr.layer in positions and tr.width_mm > 0:
            traces[positions[tr.layer]].append(tr)
    tht_poly_layers: list[list[BaseGeometry]] = [[] for _ in layers]
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if pad.drill_mm > 0 or len(pad.drill_outline_mm) >= 3:
            hole = _to_polygon_geom(
                pad.drill_outline_mm
                if len(pad.drill_outline_mm) >= 3
                else (pad.x_mm, pad.y_mm, pad.drill_mm / 2)
            )
            for i in layers:
                drills[i].append(hole)
        if not pad.is_conductive:
            continue
        multi = _is_multilayer_pad(pad, positions)
        if pad.copper_polygons:
            for cp in pad.copper_polygons:
                geom = to_poly(cp)
                if cp.layer in positions:
                    li = positions[cp.layer]
                    shapes[li].append(geom)
                    if multi or pad.drill_mm > 0:
                        tht_poly_layers[li].append(geom)
                elif cp.layer.strip().lower() in _MULTILAYER_NAMES or multi:
                    for i in layers:
                        shapes[i].append(geom)
                        if multi or pad.drill_mm > 0:
                            tht_poly_layers[i].append(geom)
        else:
            rect = _to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
            if pad.layer in positions:
                shapes[positions[pad.layer]].append(rect)
            elif multi:
                for i in layers:
                    shapes[i].append(rect)
                    tht_poly_layers[i].append(rect)

    land_trees = [shapely.STRtree(gs) if gs else None for gs in tht_poly_layers]
    active_vias = [v for v in board.vias if v.start_layer in positions and v.end_layer in positions]
    if active_vias:
        centers = shapely.points([(v.x_mm, v.y_mm) for v in active_vias])
        pad_r = np.asarray([max(0.0, v.pad_mm * 0.5) for v in active_vias], dtype=np.float64)
        drl_r = np.asarray([max(0.0, v.drill_mm * 0.5) for v in active_vias], dtype=np.float64)
        disks = np.full(len(active_vias), Polygon(), dtype=object)
        pos_pad = pad_r > 0.0
        if np.any(pos_pad):
            disks[pos_pad] = shapely.buffer(centers[pos_pad], pad_r[pos_pad], quad_segs=16)
        bores = np.full(len(active_vias), Polygon(), dtype=object)
        pos_drl = drl_r > 0.0
        if np.any(pos_drl):
            bores[pos_drl] = shapely.buffer(centers[pos_drl], drl_r[pos_drl], quad_segs=16)
    for vi, via in enumerate(active_vias):
        lo, hi = sorted((positions[via.start_layer], positions[via.end_layer]))
        disk, hole = disks[vi], bores[vi]
        via_pt = centers[vi] if via.is_tht_pad else None
        via_tol = max(0.5 * via.drill_mm, 0.05)
        for i in range(lo, hi + 1):
            drills[i].append(hole)
            # On span ends the actual THT land, not a synthetic disk, owns the copper.
            if (
                via_pt is not None
                and i in (lo, hi)
                and land_trees[i] is not None
                and land_trees[i].query(via_pt, predicate="dwithin", distance=via_tol).size
            ):
                continue
            shapes[i].append(disk)

    fill = np.zeros((len(layer_names), len(y_coords_mm), len(x_coords_mm))).view(_BoardCopperFill)
    fill.foils = [
        _FoilLayer(Polygon(), x_coords_mm.copy(), y_coords_mm.copy(), dx_mm, dy_mm) for _ in layers
    ]
    outline = getattr(board, "outline", None)
    laminate = None
    if outline and len(outline.exterior_mm) >= 3:
        laminate = _extract_polygonal(
            Polygon(outline.exterior_mm, [h for h in outline.cutouts_mm if len(h) >= 3])
        )

    parallel = len(board.traces) + len(board.pads) >= 128 or fill.size >= 65536
    laminate_wkb = shapely.to_wkb(laminate) if (parallel and laminate is not None) else None

    def integrate(i: int) -> None:
        check_solver_cancelled()
        if traces[i]:
            lines = shapely.linestrings([(tr.start_mm, tr.end_mm) for tr in traces[i]])
            radii = [tr.width_mm / 2 for tr in traces[i]]
            shapes[i].extend(shapely.buffer(lines, radii, quad_segs=16))
        # Union first: overlaps count once, and a trace may cross a pour clearance.
        # Physical drills then remove material from every overlapping primitive.
        copper = _union_and_cut_drills(shapes[i], drills[i])
        if laminate is not None:
            lam = shapely.from_wkb(laminate_wkb) if laminate_wkb is not None else laminate
            if not lam.covers(copper.envelope):
                copper = copper.intersection(lam)
                # Inputs were made valid before union and overlay. Only a
                # tangency can leave lower-dimensional members to discard.
                if not isinstance(copper, (Polygon, MultiPolygon)):
                    copper = _extract_polygonal(copper)
        fill.foils[i].polygon = copper
        fill[i] = _polygon_cell_areas(copper, x_coords_mm, y_coords_mm, dx_mm, dy_mm)

    geometry_map(integrate, layers, parallel=parallel)
    fill.setflags(write=False)
    return fill


def _is_multilayer_pad(pad: Pad, layer_idx_map: Mapping[str, int]) -> bool:
    if pad.layer in layer_idx_map:
        return False
    return pad.layer.strip().lower() in _MULTILAYER_NAMES or pad.drill_mm > 0.0


class _BoardGeometryIndex:
    """Net/layer lookup and one clearance envelope per via, shared across layers.

    The Z interval is filtered after the XY query: a through-hole on a 16-layer
    board needs one tree entry rather than 16 copies. Input order is retained.
    """

    def __init__(self, board: BoardGeometry, clearance: float = 0.1, *, index_vias: bool = True):
        self._polygons: dict[int, BaseGeometry] = {}
        self._polygon_lock = Lock()
        self.pours: dict[tuple[str, str], list[CopperPolygon]] = {}
        self.traces: dict[tuple[str, str], list[TraceSegment]] = {}
        self.pads: dict[str, list[Pad]] = {}
        self.vias: dict[str, list[Via]] = {}
        for p in board.polygons:
            self.pours.setdefault((p.net, p.layer), []).append(p)
        for t in board.traces:
            self.traces.setdefault((t.net, t.layer), []).append(t)
        for pad in board.pads:
            # A component-origin fallback and a non-plated drill are not conductors.
            # Even with a net label their bounding boxes must never bridge two islands
            # or create a synthetic plated barrel. Separate copper polygons stay intact.
            if not pad.is_conductive:
                continue
            self.pads.setdefault(pad.net, []).append(pad)
        order = {layer.name: i for i, layer in enumerate(board.copper_layers())}
        candidates = []
        for via in board.vias:
            self.vias.setdefault(via.net, []).append(via)
            if index_vias and via.start_layer in order and via.end_layer in order:
                candidates.append(via)
        self.index = None
        if candidates and board.polygons:
            self.net = np.asarray([v.net for v in candidates], dtype=object)
            start = np.asarray([order[v.start_layer] for v in candidates])
            end = np.asarray([order[v.end_layer] for v in candidates])
            self.lo, self.hi = np.minimum(start, end), np.maximum(start, end)
            self.radius = np.asarray(
                [max(v.pad_mm, v.drill_mm) / 2 + clearance for v in candidates]
            )
            self.x = np.asarray([v.x_mm for v in candidates])
            self.y = np.asarray([v.y_mm for v in candidates])
            r = self.radius
            self.index = LayerSpatialIndex(
                shapely.box(self.x - r, self.y - r, self.x + r, self.y + r)
            )

    def polygon(self, p: CopperPolygon) -> BaseGeometry:
        # The immutable board snapshot keeps each source object alive.
        pid = id(p)
        with self._polygon_lock:
            cached = self._polygons.get(pid)
        if cached is not None:
            return cached
        sig = None
        if len(p.holes_mm) >= 16 and len(p.exterior_mm) >= 3:
            sig = (
                len(p.exterior_mm),
                len(p.holes_mm),
                p.exterior_mm[0],
                p.holes_mm[0][0] if p.holes_mm[0] else None,
            )
            twin_wkb = None
            with self._polygon_lock:
                for prev_cp, prev_wkb in getattr(self, "_twin_polys_wkb", {}).get(sig, ()):
                    if prev_cp.exterior_mm == p.exterior_mm and prev_cp.holes_mm == p.holes_mm:
                        twin_wkb = prev_wkb
                        break
            if twin_wkb is not None:
                cloned = shapely.from_wkb(twin_wkb)
                with self._polygon_lock:
                    existing = self._polygons.get(pid)
                    if existing is not None:
                        return existing
                    self._polygons[pid] = cloned
                    return cloned
        built = _to_polygon_geom(p)
        built_wkb = shapely.to_wkb(built) if sig is not None else None
        with self._polygon_lock:
            existing = self._polygons.get(pid)
            if existing is not None:
                return existing
            self._polygons[pid] = built
            if sig is not None and built_wkb is not None:
                if not hasattr(self, "_twin_polys_wkb"):
                    self._twin_polys_wkb: dict[tuple, list[tuple[CopperPolygon, bytes]]] = {}
                self._twin_polys_wkb.setdefault(sig, []).append((p, built_wkb))
            return built

    def cut_foreign_vias(self, pour: BaseGeometry, net: str, layer: int) -> BaseGeometry:
        if self.index is None or pour.is_empty:
            return pour
        _, match = self.index.query(shapely.get_parts(pour))
        ids = np.unique(match)
        ids = ids[(self.net[ids] != net) & (self.lo[ids] <= layer) & (layer <= self.hi[ids])]
        if not len(ids):
            return pour
        points = shapely.points(self.x[ids], self.y[ids])
        # Preserve the old polygonal coarse acceptance test (not just d <= r).
        prep(pour)
        radii = self.radius[ids]
        keep = shapely.intersects(pour, shapely.buffer(points, radii, quad_segs=4))
        if not np.any(keep):
            return pour
        voids = shapely.buffer(points[keep], radii[keep], quad_segs=12)
        return _extract_polygonal(pour.difference(unary_union(voids)))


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
                pad.drill_mm
                if pad.drill_mm > 0.0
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
            on_this_layer = pad.layer == layer.name or (is_multi and l_i in (0, n_layers - 1))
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


def _pad_copper_layer(pad: Pad, layer_names: Sequence[str]) -> str:
    """Resolve a pad's layer name, mapping Multi-Layer/THT pads onto the top copper layer."""
    if pad.layer in layer_names:
        return pad.layer
    if layer_names and (pad.layer.strip().lower() in _MULTILAYER_NAMES or pad.drill_mm > 0.0):
        return layer_names[0]
    return pad.layer


@dataclass(frozen=True, slots=True)
class _CachedViaSegment:
    l_a: int
    l_b: int
    seg_len_m: float
    r_seg_20c: float
    edge_start: int
    edge_end: int
    u_cells: np.ndarray
    v_cells: np.ndarray
    traversed_layers: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _CachedViaMeta:
    via: ViaSpec
    direction_sign: float
    total_barrel_m: float
    r_nom_20c: float
    segments: tuple[_CachedViaSegment, ...]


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
                    layer_specs[i],
                    prepared[i],
                    copper_mask[i],
                    x_coords_mm,
                    y_coords_mm,
                    dx_mm,
                    dy_mm,
                    void_masks[i],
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
            alpha_piece = np.broadcast_to(alpha[:, 0, 0], (len(self.layer_names),))[
                self.copper_coords[ids, 0]
            ]
            sigma_flat[ids] = 1 / (copper_resistivity(20.0) * (1 + alpha_piece * (temps - 20.0)))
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
                options = pieces if pieces else ((int(self.cell_id[key]), cell, cell_area),)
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


def _terminal_geometry(region: Any) -> BaseGeometry | None:
    """Shapely geometry of a terminal region (None for raster masks)."""
    if isinstance(region, BaseGeometry):
        return region
    if isinstance(region, np.ndarray):
        return None
    if (
        isinstance(region, tuple)
        and len(region) == 2
        and all(isinstance(v, (int, float)) for v in region)
    ):
        return Point(float(region[0]), float(region[1]))
    if (
        isinstance(region, tuple)
        and len(region) == 4
        and all(isinstance(v, (int, float)) for v in region)
    ):
        cx, cy, w, h = (float(v) for v in region)
        if w > 0.0 and h > 0.0:
            return box(cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h)
        return Point(cx, cy)
    if isinstance(region, Sequence) and len(region) >= 3:
        return _extract_polygonal(Polygon(region))
    return None


def _board_extent_mm(board: BoardGeometry) -> tuple[float, float, float, float]:
    """Bounding box (mm) of outline and all copper features including widths and pad sizes."""
    xs: list[float] = []
    ys: list[float] = []
    if board.outline and board.outline.exterior_mm:
        for x, y in board.outline.exterior_mm:
            xs.append(x)
            ys.append(y)
    for poly in board.polygons:
        for x, y in poly.exterior_mm:
            xs.append(x)
            ys.append(y)
    for tr in board.traces:
        hw = 0.5 * max(tr.width_mm, 0.0)
        for x, y in (tr.start_mm, tr.end_mm):
            xs.extend((x - hw, x + hw))
            ys.extend((y - hw, y + hw))
    for pad in board.pads:
        hw = 0.5 * max(pad.width_mm, 0.0)
        hh = 0.5 * max(pad.height_mm, 0.0)
        xs.extend((pad.x_mm - hw, pad.x_mm + hw))
        ys.extend((pad.y_mm - hh, pad.y_mm + hh))
    for via in board.vias:
        r = 0.5 * max(via.pad_mm, via.drill_mm, 0.0)
        xs.extend((via.x_mm - r, via.x_mm + r))
        ys.extend((via.y_mm - r, via.y_mm + r))
    if not xs:
        raise ValueError("BoardGeometry has no outline or copper geometry to grid.")
    return (min(xs), min(ys), max(xs), max(ys))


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
