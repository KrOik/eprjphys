"""Shared public 2.5D PCB geometry, layer stackup, and rasterization helpers."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

import numpy as np
import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, TraceSegment, Via
from eprjphys.core.units import oz_to_m
from eprjphys.solvers.dc_types import DcIr25DResult
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.raster_ops import (
    LayerSpatialIndex,
    geometry_map,
    grid_windows,
    supercover_cells,
    window_cells,
)

__all__ = [
    "BoardGeometryIndex",
    "CachedViaMeta",
    "LayerCopperSpec",
    "Point2D",
    "ViaSpec",
    "WIDTH_SCALED_TRACE_CELLS",
    "board_extent_mm",
    "board_layer_z_positions_mm",
    "coerce_layer_spec",
    "coerce_via_spec",
    "extract_polygonal",
    "is_multilayer_pad",
    "iter_geom_parts",
    "pad_copper_layer",
    "polygon_cell_areas",
    "rasterize_board_copper_fill",
    "rasterize_geometry",
    "rasterize_part_boxes",
    "rasterize_rects_and_disks_and_traces",
    "rasterize_trace_supercover",
    "repair_polygon_with_holes",
    "resolve_layer_z_mm",
    "sub_cell_copper_fraction",
    "terminal_geometry",
    "terminal_to_mask",
    "to_polygon_geom",
    "trace_to_polygon",
]


Point2D = tuple[float, float]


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


def repair_polygon_with_holes(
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
            base = _extract_polygonal_direct(
                ext.difference(shapely.union_all(h_polys[clean_idx]))
            )
    else:
        base = ext
        if len(clean_idx):
            base = _extract_polygonal_direct(
                base.difference(shapely.union_all(h_polys[clean_idx]))
            )
    dirty_valid = h_polys[dirty & ~empty_h]
    if len(dirty_valid):
        base = _extract_polygonal_direct(
            base.difference(shapely.union_all(dirty_valid))
        )
    return base


def extract_polygonal(geom: BaseGeometry | None) -> BaseGeometry:
    """Clean dirty geometry via make_valid / buffer(0) and keep polygonal parts only."""
    if geom is None or geom.is_empty:
        return Polygon()
    if not geom.is_valid and isinstance(geom, Polygon) and len(geom.interiors) >= 32:
        ext_pts = list(geom.exterior.coords)
        hole_pts = [list(r.coords) for r in geom.interiors]
        return repair_polygon_with_holes(ext_pts, hole_pts)
    return _extract_polygonal_direct(geom)


def to_polygon_geom(item: Any) -> BaseGeometry:
    """Convert raw polygon specs, CopperPolygon, circle tuples, or Shapely geoms to polygons."""
    if isinstance(item, BaseGeometry):
        return extract_polygonal(item)
    if isinstance(item, CopperPolygon):
        if len(item.exterior_mm) < 3:
            return Polygon()
        holes = [h for h in item.holes_mm if len(h) >= 3]
        raw_poly = Polygon(item.exterior_mm, holes=holes)
        if raw_poly.is_valid:
            return raw_poly
        if len(holes) >= 16:
            return repair_polygon_with_holes(item.exterior_mm, holes)
        return extract_polygonal(raw_poly)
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
        return extract_polygonal(Polygon(item))
    return Polygon()


def trace_to_polygon(item: Any, cap_style: str = "round") -> BaseGeometry:
    """Convert TraceSegment, (start, end, width), or LineString into a polygonal copper strip."""
    if isinstance(item, TraceSegment):
        if item.width_mm <= 0.0:
            return Polygon()
        line = LineString([item.start_mm, item.end_mm])
        if line.length == 0.0:
            return Point(item.start_mm).buffer(0.5 * item.width_mm, quad_segs=12)
        return extract_polygonal(line.buffer(0.5 * item.width_mm, cap_style=cap_style))
    if isinstance(item, tuple) and len(item) == 3:
        p0, p1, width_mm = item
        width = float(width_mm)
        if width <= 0.0:
            return Polygon()
        line = LineString([p0, p1])
        if line.length == 0.0:
            return Point(p0).buffer(0.5 * width, quad_segs=12)
        return extract_polygonal(line.buffer(0.5 * width, cap_style=cap_style))
    if isinstance(item, BaseGeometry):
        return extract_polygonal(item)
    return Polygon()


def coerce_layer_spec(spec: LayerCopperSpec | Mapping[str, Any]) -> LayerCopperSpec:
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


def coerce_via_spec(item: ViaSpec | Via, idx: int) -> ViaSpec:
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


def resolve_layer_z_mm(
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


def iter_geom_parts(geom: BaseGeometry) -> list[BaseGeometry]:
    """Flatten MultiPolygon / GeometryCollection into leaf geometries."""
    if geom.is_empty:
        return []
    if hasattr(geom, "geoms"):
        parts: list[BaseGeometry] = []
        for sub in geom.geoms:  # type: ignore[attr-defined]
            parts.extend(iter_geom_parts(sub))
        return parts
    return [geom]


def rasterize_part_boxes(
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


def rasterize_trace_supercover(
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


WIDTH_SCALED_TRACE_CELLS = 4.0


_MAX_TRACE_FRACTION = 8.0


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


def rasterize_rects_and_disks_and_traces(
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
                for p_ids, rr, cc in window_cells(
                    r0[a_idx], r1[a_idx], c0[a_idx], c1[a_idx]
                ):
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
                for p_ids, rr, cc in window_cells(
                    r0[a_idx], r1[a_idx], c0[a_idx], c1[a_idx]
                ):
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
            (dist <= bands[tr, None]) & (row0 <= rr) & (rr < row1)
            & (col0 <= cc) & (cc < col1)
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
                ax_all[seg_i], ay_all[seg_i], bx_all[seg_i], by_all[seg_i],
                bxmin, bymin, bxmax, bymax,
            )
            side = ~on[sl]
            if np.any(side):
                if use_round_exact:
                    si = seg_i[side]
                    touches[sl][side] = _round_traces_intersect_boxes(
                        ax_all[si], ay_all[si], bx_all[si], by_all[si],
                        0.5 * widths[si],
                        bxmin[side], bymin[side], bxmax[side], bymax[side],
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


def sub_cell_copper_fraction(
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


def rasterize_geometry(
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
    for part in iter_geom_parts(geom):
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
            rasterize_part_boxes(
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


def terminal_to_mask(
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
        return rasterize_geometry(
            region, x_coords_mm, y_coords_mm, dx_mm, dy_mm, fallback_nearest=True
        )
    if (
        isinstance(region, tuple)
        and len(region) == 2
        and all(isinstance(v, (int, float)) for v in region)
    ):
        pt = Point(float(region[0]), float(region[1]))
        return rasterize_geometry(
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
        return rasterize_geometry(
            geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm, fallback_nearest=True
        )
    if isinstance(region, Sequence) and len(region) >= 3:
        return rasterize_geometry(
            extract_polygonal(Polygon(region)),
            x_coords_mm,
            y_coords_mm,
            dx_mm,
            dy_mm,
            fallback_nearest=True,
        )
    raise TypeError(f"Unsupported terminal region type: {type(region)!r}")


def board_layer_z_positions_mm(
    board: BoardGeometry,
    default_board_thickness_mm: float = 1.6,
) -> dict[str, float]:
    """Compute copper layer Z center coordinates (mm) from BoardGeometry stackup."""
    from eprjphys.core.ir import copper_layer_z_mm

    return copper_layer_z_mm(board, default_board_thickness_mm)


def polygon_cell_areas(
    copper: BaseGeometry, x: np.ndarray, y: np.ndarray, dx: float, dy: float,
    *, perimeter_mm: np.ndarray | None = None,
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
            self.dx != dx or self.dy != dy
            or not np.array_equal(self.x, x) or not np.array_equal(self.y, y)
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
            self.ndim == 3 and isinstance(key, (int, np.integer))
            and hasattr(self, "foils") and isinstance(view, _BoardCopperFill)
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
                clipped = clip_rect(
                    g, x_edges[c], y_edges[r], x_edges[c + 1], y_edges[r + 1]
                )
                ok = (
                    shapely.is_valid(clipped)
                    & (np.abs(shapely.area(clipped) / (dx * dy) - area[r, c]) < 1e-10)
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
                    left <= xmin and bottom <= ymin and right >= xmax and top >= ymax
                    and isinstance(g, Polygon) and shapely.get_num_coordinates(g) == 5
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
                            xmin <= left and ymin <= bottom and xmax >= right and ymax >= top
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
        distance = shapely.distance(
            sub_centers[inv_needed[:n_ex]], sub_centers[inv_needed[n_ex:]]
        )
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
                length[complex_face] = shapely.length(shapely.intersection(
                    parts[i[complex_face]], parts[j[complex_face]]
                ))
            hit = length > 0
            uu.append(nodes[i[hit]])
            vv.append(nodes[j[hit]])
            factors.append(length[hit] / pitch)
    return _FoilGraph(
        np.concatenate(uu), np.concatenate(vv), np.concatenate(factors), cell[extra], substrate,
        parts[extra], parts[first[extra]],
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
                    uniq_p[multi].tolist(), first_p[multi].tolist(),
                    counts_p[multi].tolist(), strict=True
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


def rasterize_board_copper_fill(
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
    to_poly = _poly_cache or to_polygon_geom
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
                    geom_p = to_polygon_geom(poly)
                    local_twin_polys.setdefault(sig, []).append((poly, shapely.to_wkb(geom_p)))
            else:
                geom_p = to_polygon_geom(poly)
            shapes[positions[poly.layer]].append(geom_p)
    for pour in getattr(board, "pours", ()) or ():
        if pour.layer in positions and (pour.net, pour.layer) not in poured:
            shapes[positions[pour.layer]].append(to_polygon_geom(pour.exterior_mm))
    for tr in board.traces:
        if tr.layer in positions and tr.width_mm > 0:
            traces[positions[tr.layer]].append(tr)
    tht_poly_layers: list[list[BaseGeometry]] = [[] for _ in layers]
    for pad in board.pads:
        if pad.is_placeholder:
            continue
        if pad.drill_mm > 0 or len(pad.drill_outline_mm) >= 3:
            hole = to_polygon_geom(
                pad.drill_outline_mm
                if len(pad.drill_outline_mm) >= 3
                else (pad.x_mm, pad.y_mm, pad.drill_mm / 2)
            )
            for i in layers:
                drills[i].append(hole)
        if not pad.is_conductive:
            continue
        multi = is_multilayer_pad(pad, positions)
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
            rect = to_polygon_geom((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm))
            if pad.layer in positions:
                shapes[positions[pad.layer]].append(rect)
            elif multi:
                for i in layers:
                    shapes[i].append(rect)
                    tht_poly_layers[i].append(rect)

    land_trees = [shapely.STRtree(gs) if gs else None for gs in tht_poly_layers]
    active_vias = [
        v for v in board.vias if v.start_layer in positions and v.end_layer in positions
    ]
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
        _FoilLayer(Polygon(), x_coords_mm.copy(), y_coords_mm.copy(), dx_mm, dy_mm)
        for _ in layers
    ]
    outline = getattr(board, "outline", None)
    laminate = None
    if outline and len(outline.exterior_mm) >= 3:
        laminate = extract_polygonal(Polygon(
            outline.exterior_mm, [h for h in outline.cutouts_mm if len(h) >= 3]
        ))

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
                    copper = extract_polygonal(copper)
        fill.foils[i].polygon = copper
        fill[i] = polygon_cell_areas(copper, x_coords_mm, y_coords_mm, dx_mm, dy_mm)

    geometry_map(integrate, layers, parallel=parallel)
    fill.setflags(write=False)
    return fill


def is_multilayer_pad(pad: Pad, layer_idx_map: Mapping[str, int]) -> bool:
    if pad.layer in layer_idx_map:
        return False
    return pad.layer.strip().lower() in _MULTILAYER_NAMES or pad.drill_mm > 0.0


class BoardGeometryIndex:
    """Net/layer lookup and one clearance envelope per via, shared across layers.

    The Z interval is filtered after the XY query: a through-hole on a 16-layer
    board needs one tree entry rather than 16 copies. Input order is retained.
    """

    def __init__(
        self, board: BoardGeometry, clearance: float = 0.1, *, index_vias: bool = True
    ):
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
        built = to_polygon_geom(p)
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
        return extract_polygonal(pour.difference(unary_union(voids)))


def pad_copper_layer(pad: Pad, layer_names: Sequence[str]) -> str:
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
class CachedViaMeta:
    via: ViaSpec
    direction_sign: float
    total_barrel_m: float
    r_nom_20c: float
    segments: tuple[_CachedViaSegment, ...]


def terminal_geometry(region: Any) -> BaseGeometry | None:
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
        return extract_polygonal(Polygon(region))
    return None


def board_extent_mm(board: BoardGeometry) -> tuple[float, float, float, float]:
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
