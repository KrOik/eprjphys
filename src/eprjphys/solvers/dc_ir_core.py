"""Core 2.5D multi-layer polygon DC IR-Drop FVM engine with geometry/topology caching."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import shapely
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.sparse.linalg import LinearOperator, cg, splu, spsolve
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, TraceSegment, Via
from eprjphys.core.units import CU_ALPHA_20C, mm_to_m, oz_to_m
from eprjphys.solvers.analytical import copper_resistivity, via_barrel_resistance_ohm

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


@dataclass(frozen=True, slots=True)
class TerminalSpec:
    """Voltage source (Dirichlet) or current sink (Neumann) boundary terminal."""

    name: str
    layer: str
    region: Any
    voltage_v: float | None = None
    current_a: float | None = None


@dataclass(frozen=True, slots=True)
class ViaCurrentResult:
    """Solved vertical current and Joule dissipation for a single via."""

    via_id: str
    net: str
    x_mm: float
    y_mm: float
    start_layer: str
    end_layer: str
    drill_mm: float
    pad_mm: float
    plating_m: float
    barrel_length_m: float
    resistance_ohm: float
    current_a: float
    joule_power_w: float
    connected: bool = True
    segment_currents_a: dict[tuple[str, str], float] = field(default_factory=dict)

    @property
    def abs_current_a(self) -> float:
        return abs(self.current_a)


@dataclass(frozen=True, slots=True)
class CurrentHotspot:
    """Ranked local current-density bottleneck hotspot."""

    rank: int
    layer: str
    x_mm: float
    y_mm: float
    current_density_a_per_mm2: float
    voltage_v: float
    ir_drop_mv: float
    local_joule_w_per_mm2: float


@dataclass(slots=True)
class DcIr25DResult:
    """Full 2.5D multi-layer DC IR-Drop solution."""

    layer_names: tuple[str, ...]
    layer_thicknesses_m: tuple[float, ...]
    layer_z_mm: tuple[float, ...]
    x_coords_mm: np.ndarray
    y_coords_mm: np.ndarray
    dx_mm: float
    dy_mm: float
    copper_mask: np.ndarray
    active_mask: np.ndarray
    voltage_v: np.ndarray
    current_density_a_per_mm2: np.ndarray
    joule_power_map_w: np.ndarray
    max_ir_drop_v: float
    sink_avg_ir_drop_v: float
    effective_resistance_ohm: float
    total_current_a: float
    source_current_a: float
    joule_power_w: float
    peak_current_density_a_per_mm2: float
    active_cell_count: int
    island_count: int
    island_cell_count: int
    via_currents: list[ViaCurrentResult]
    hotspots: list[CurrentHotspot]
    solver_used: str
    residual_norm: float
    reference_voltage_v: float
    skipped_sinks: tuple[str, ...] = ()
    sink_voltages_v: dict[str, float] = field(default_factory=dict)
    component_ir_drops_mv: dict[str, float] = field(default_factory=dict)
    roi_refinement: Any = None
    # Per-cell in-plane conductance factor (1.0 = full copper cell). Width-true trace scaling
    # stores the trace's copper width / cell size here; edge conductance between two cells is
    # `sigma * t * harmonic_mean(scale_a, scale_b)` (times dy/dx for x edges).
    conductance_scale: np.ndarray | None = None

    def layer_voltage(self, layer: str) -> np.ndarray:
        return self.voltage_v[self.layer_names.index(layer)]

    def layer_current_density(self, layer: str) -> np.ndarray:
        return self.current_density_a_per_mm2[self.layer_names.index(layer)]


def _extract_polygonal(geom: BaseGeometry | None) -> BaseGeometry:
    """Clean dirty geometry via make_valid / buffer(0) and keep polygonal parts only."""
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


def _to_polygon_geom(item: Any) -> BaseGeometry:
    """Convert raw polygon specs, CopperPolygon, circle tuples, or Shapely geoms to polygons."""
    if isinstance(item, BaseGeometry):
        return _extract_polygonal(item)
    if isinstance(item, CopperPolygon):
        if len(item.exterior_mm) < 3:
            return Polygon()
        holes = [h for h in item.holes_mm if len(h) >= 3]
        return _extract_polygonal(Polygon(item.exterior_mm, holes=holes))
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
        return LayerCopperSpec(
            name=str(spec["name"]),
            thickness_m=float(thickness_m),
            polygons=spec.get("polygons", ()),
            traces=spec.get("traces", ()),
            antipads=spec.get("antipads", ()),
            z_mm=float(spec["z_mm"]) if spec.get("z_mm") is not None else None,
            copper_mask=spec.get("copper_mask"),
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


def _sub_cell_copper_fraction(
    copper_mask: np.ndarray,
    layer_narrow_traces: Sequence[Sequence[tuple[BaseGeometry, BaseGeometry, float, float, float]]],
    layer_wide_parts: Sequence[Sequence[BaseGeometry]],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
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

    Each entry of `layer_narrow_traces` is ``(outline, centreline, |dx|, |dy|, width)`` in mm.
    """
    h = math.sqrt(dx_mm * dy_mm)
    ny, nx = copper_mask.shape[1:]
    x_origin = float(x_coords_mm[0]) - 0.5 * dx_mm
    y_origin = float(y_coords_mm[0]) - 0.5 * dy_mm
    frac = np.ones(copper_mask.shape, dtype=np.float64)
    changed = False
    for l_idx, narrow in enumerate(layer_narrow_traces):
        if not narrow:
            continue
        layer_mask = copper_mask[l_idx]
        cover = np.zeros(layer_mask.shape, dtype=np.float64)
        off_line = np.zeros(layer_mask.shape, dtype=bool)
        for outline, line, span_x, span_y, width in narrow:
            length = math.hypot(span_x, span_y)
            if length <= 1.0e-9 or width <= 0.0:
                continue
            band = int(math.ceil(0.5 * width / min(dx_mm, dy_mm))) + 1
            minx, miny, maxx, maxy = outline.bounds
            c0 = max(0, int(math.floor((minx - x_origin) / dx_mm)) - 1)
            c1 = min(nx, int(math.ceil((maxx - x_origin) / dx_mm)) + 1)
            r0 = max(0, int(math.floor((miny - y_origin) / dy_mm)) - 1)
            r1 = min(ny, int(math.ceil((maxy - y_origin) / dy_mm)) + 1)
            if c0 >= c1 or r0 >= r1:
                continue
            path = np.zeros((r1 - r0, c1 - c0), dtype=bool)
            _rasterize_trace_supercover(
                line, path, x_coords_mm[c0:c1], y_coords_mm[r0:r1], dx_mm, dy_mm
            )
            n_path = int(np.count_nonzero(path))
            if n_path == 0:
                continue
            # Only cells within the trace half-width of the centreline can touch it, which
            # keeps the cost linear in trace length.
            near = path.copy()
            for _ in range(band):
                grown = near.copy()
                grown[1:, :] |= near[:-1, :]
                grown[:-1, :] |= near[1:, :]
                grown[:, 1:] |= near[:, :-1]
                grown[:, :-1] |= near[:, 1:]
                near = grown
            near &= layer_mask[r0:r1, c0:c1]
            pr, pc = np.nonzero(near)
            if len(pr) == 0:
                continue
            gx = x_coords_mm[c0 + pc]
            gy = y_coords_mm[r0 + pr]
            boxes = shapely.box(
                gx - 0.5 * dx_mm, gy - 0.5 * dy_mm, gx + 0.5 * dx_mm, gy + 0.5 * dy_mm
            )
            on_line = shapely.intersects(line, boxes)
            n_hit = int(np.count_nonzero(on_line))
            if n_hit == 0:
                continue
            f = (width / h) * ((span_x + span_y) / length) * min(1.0, n_path / n_hit)
            rr = r0 + pr[on_line]
            cc = c0 + pc[on_line]
            cover[rr, cc] = np.maximum(cover[rr, cc], f)
            touched = (~on_line) & shapely.intersects(outline, boxes)
            off_line[r0 + pr[touched], c0 + pc[touched]] = True
        cover[off_line & (cover <= 0.0)] = _MIN_SUB_CELL_FRACTION
        touched_cells = cover > 0.0
        if not np.any(touched_cells):
            continue
        rr, cc = np.nonzero(touched_cells)
        cell_frac = cover[rr, cc]
        wide = [g for g in layer_wide_parts[l_idx] if not g.is_empty]
        if wide:
            tree = shapely.STRtree(wide)
            boxes = shapely.box(
                x_coords_mm[cc] - 0.5 * dx_mm,
                y_coords_mm[rr] - 0.5 * dy_mm,
                x_coords_mm[cc] + 0.5 * dx_mm,
                y_coords_mm[rr] + 0.5 * dy_mm,
            )
            box_idx, part_idx = tree.query(boxes, predicate="intersects")
            if len(box_idx):
                wide_arr = np.asarray(wide, dtype=object)
                areas = shapely.area(shapely.intersection(boxes[box_idx], wide_arr[part_idx])) / (
                    dx_mm * dy_mm
                )
                wide_frac = np.zeros(len(rr), dtype=np.float64)
                np.add.at(wide_frac, box_idx, areas)
                centers = shapely.points(x_coords_mm[cc], y_coords_mm[rr])
                pt_idx, _ = tree.query(centers, predicate="intersects")
                wide_frac[pt_idx] = 1.0
                cell_frac = np.maximum(cell_frac, np.minimum(wide_frac, 1.0))
        frac[l_idx, rr, cc] = np.clip(cell_frac, _MIN_SUB_CELL_FRACTION, _MAX_TRACE_FRACTION)
        changed = True
    return frac if changed else None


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
    for part in _iter_geom_parts(geom):
        p_minx, p_miny, p_maxx, p_maxy = part.bounds
        is_narrow_or_small = (
            part.area == 0.0 or (p_maxx - p_minx) < small_x or (p_maxy - p_miny) < small_y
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


def _solve_spd_system(
    mat_csr: csr_matrix,
    rhs: np.ndarray,
    solver: str,
    amg_threshold: int,
) -> tuple[np.ndarray, str, float]:
    """Solve an SPD conductance system with PyAMG (for large grids) or SciPy spsolve."""
    n = mat_csr.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.float64), "trivial", 0.0

    rhs_norm = float(np.linalg.norm(rhs))
    denom = max(rhs_norm, 1.0e-30)

    use_amg = solver == "pyamg" or (solver == "auto" and n >= amg_threshold)
    if use_amg:
        try:
            import pyamg  # type: ignore[import-untyped]

            ml = pyamg.ruge_stuben_solver(mat_csr)
            sol = ml.solve(rhs, tol=1.0e-10, accel="cg", maxiter=500)
            res = float(np.linalg.norm(mat_csr @ sol - rhs)) / denom
            if np.all(np.isfinite(sol)) and res < 1.0e-8:
                return np.asarray(sol, dtype=np.float64), "pyamg", res
        except Exception:
            if solver == "pyamg":
                raise

    sol_direct = np.asarray(spsolve(mat_csr.tocsc(), rhs), dtype=np.float64)
    res_direct = float(np.linalg.norm(mat_csr @ sol_direct - rhs)) / denom
    return sol_direct, "spsolve", res_direct


class _CachedSpdFactorSolver:
    """Reusable SPD linear solver caching SuperLU factorization as a CG preconditioner.

    For temperature-dependent DC IR and radiation-coupled thermal sweeps, the matrix
    sparsity pattern is fixed and values shift smoothly. Factoring the initial SPD
    matrix once with `splu` and solving subsequent matrices via LU-preconditioned CG
    converges to <1e-10 relative residual in 2-5 iterations without refactorizing.
    """

    __slots__ = ("_lu", "_n", "_last_sol")

    def __init__(self) -> None:
        self._lu: Any = None
        self._n: int = 0
        self._last_sol: np.ndarray | None = None

    def solve(
        self,
        mat_csr: csr_matrix,
        rhs: np.ndarray,
        *,
        solver: str = "auto",
        amg_threshold: int = 4_000,
        x0: np.ndarray | None = None,
    ) -> tuple[np.ndarray, str, float]:
        n = mat_csr.shape[0]
        if n == 0:
            return np.zeros(0, dtype=np.float64), "trivial", 0.0

        rhs_norm = float(np.linalg.norm(rhs))
        denom = max(rhs_norm, 1.0e-30)

        use_amg = solver == "pyamg" or (solver == "auto" and n >= amg_threshold)
        if use_amg:
            try:
                import pyamg  # type: ignore[import-untyped]

                ml = pyamg.ruge_stuben_solver(mat_csr)
                sol = ml.solve(rhs, tol=1.0e-10, accel="cg", maxiter=500)
                res = float(np.linalg.norm(mat_csr @ sol - rhs)) / denom
                if np.all(np.isfinite(sol)) and res < 1.0e-8:
                    sol_arr = np.asarray(sol, dtype=np.float64)
                    self._last_sol = sol_arr
                    return sol_arr, "pyamg", res
            except Exception:
                if solver == "pyamg":
                    raise

        if self._lu is not None and self._n == n:
            try:
                precond = LinearOperator(
                    (n, n),
                    matvec=self._lu.solve,
                    dtype=np.float64,
                )
                init_x = x0 if (x0 is not None and x0.shape == (n,)) else self._last_sol
                sol_cg, _ = cg(
                    mat_csr,
                    rhs,
                    x0=init_x,
                    rtol=1.0e-11,
                    atol=0.0,
                    maxiter=25,
                    M=precond,
                )
                res_cg = float(np.linalg.norm(mat_csr @ sol_cg - rhs)) / denom
                if np.all(np.isfinite(sol_cg)) and res_cg < 1.0e-9:
                    sol_arr = np.asarray(sol_cg, dtype=np.float64)
                    self._last_sol = sol_arr
                    return sol_arr, "spsolve", res_cg
            except Exception:
                pass

        # Initial or fallback direct factorization (cached for all subsequent solves).
        self._lu = splu(mat_csr.tocsc())
        self._n = n
        sol_direct = np.asarray(self._lu.solve(rhs), dtype=np.float64)
        res_direct = float(np.linalg.norm(mat_csr @ sol_direct - rhs)) / denom
        self._last_sol = sol_direct
        return sol_direct, "spsolve", res_direct


def _extract_top_hotspots(
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    j_mag: np.ndarray,
    voltage_v: np.ndarray,
    joule_map_w: np.ndarray,
    v_ref: float,
    top_n: int,
    min_separation_mm: float,
) -> list[CurrentHotspot]:
    """Extract Top-N spatially separated current-density bottleneck hotspots."""
    if top_n <= 0:
        return []
    valid = np.isfinite(j_mag) & (j_mag > 0.0)
    if not np.any(valid):
        return []

    coords = np.argwhere(valid)
    vals = j_mag[valid]
    order = np.lexsort((coords[:, 2], coords[:, 1], coords[:, 0], -np.round(vals, 6)))
    cell_area_mm2 = dx_mm * dy_mm
    sep_sq = min_separation_mm * min_separation_mm

    hotspots: list[CurrentHotspot] = []
    selected: list[tuple[int, float, float]] = []

    for pos in order:
        l_idx, r, c = int(coords[pos, 0]), int(coords[pos, 1]), int(coords[pos, 2])
        x_val = float(x_coords_mm[c])
        y_val = float(y_coords_mm[r])

        too_close = False
        for sl, sx, sy in selected:
            if sl == l_idx and ((x_val - sx) ** 2 + (y_val - sy) ** 2) < sep_sq:
                too_close = True
                break
        if too_close:
            continue

        v_here = float(voltage_v[l_idx, r, c])
        hotspots.append(
            CurrentHotspot(
                rank=len(hotspots) + 1,
                layer=layer_names[l_idx],
                x_mm=x_val,
                y_mm=y_val,
                current_density_a_per_mm2=float(j_mag[l_idx, r, c]),
                voltage_v=v_here,
                ir_drop_mv=float((v_ref - v_here) * 1.0e3),
                local_joule_w_per_mm2=float(joule_map_w[l_idx, r, c] / cell_area_mm2),
            )
        )
        selected.append((l_idx, x_val, y_val))
        if len(hotspots) >= top_n:
            break

    return hotspots


def _board_layer_z_positions_mm(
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


def _is_multilayer_pad(pad: Pad, layer_idx_map: Mapping[str, int]) -> bool:
    if pad.layer in layer_idx_map:
        return False
    return pad.layer.strip().lower() in _MULTILAYER_NAMES or pad.drill_mm > 0.0


def build_board_layer_specs(
    board: BoardGeometry,
    net: str,
    *,
    subtract_foreign_via_antipads: bool = True,
    antipad_clearance_mm: float = 0.1,
    default_board_thickness_mm: float = 1.6,
    clip_bounds_mm: tuple[float, float, float, float] | None = None,
) -> tuple[list[LayerCopperSpec], list[Via]]:
    """Construct `LayerCopperSpec`s and `Via` list for *net* on *board*.

    Handles Multi-Layer (THT) pads by placing their pad copper on outer layers
    and adding a plated barrel via if one does not already exist at that pad.
    Optional *clip_bounds_mm* pre-filters geometry for fast local ROI extraction.
    """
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

    net_vias = [v for v in board.vias if v.net == net]
    foreign_vias = [v for v in board.vias if v.net != net]

    # Synthesize through-hole barrels for Multi-Layer pads on this net if missing.
    existing_via_xy = [(v.x_mm, v.y_mm) for v in net_vias]
    multilayer_pads: list[Pad] = []
    for pad in board.pads:
        if pad.net == net and _is_multilayer_pad(pad, layer_idx_map):
            multilayer_pads.append(pad)
            if n_layers >= 2:
                has_via = any(
                    abs(pad.x_mm - vx) < 0.05 and abs(pad.y_mm - vy) < 0.05
                    for vx, vy in existing_via_xy
                )
                if not has_via:
                    drill = (
                        pad.drill_mm
                        if pad.drill_mm > 0.0
                        else max(0.3, 0.5 * min(pad.width_mm, pad.height_mm))
                    )
                    net_vias.append(
                        Via(
                            net=net,
                            x_mm=pad.x_mm,
                            y_mm=pad.y_mm,
                            drill_mm=drill,
                            pad_mm=max(pad.width_mm, pad.height_mm, drill + 0.2),
                            start_layer=top_name,
                            end_layer=bot_name,
                            is_tht_pad=True,
                        )
                    )
                    existing_via_xy.append((pad.x_mm, pad.y_mm))

    if clip_bounds_mm is not None:
        v_margin = 2.0
        net_vias = [
            v
            for v in net_vias
            if (c_xmin - v_margin <= v.x_mm <= c_xmax + v_margin)
            and (c_ymin - v_margin <= v.y_mm <= c_ymax + v_margin)
        ]

    layer_specs: list[LayerCopperSpec] = []
    for l_i, layer in enumerate(copper_layers):
        raw_pours = list(board.polygons_on_layer(layer.name, net=net))
        polys: list[Any] = []
        if subtract_foreign_via_antipads and raw_pours:
            pour_geoms = [_to_polygon_geom(p) for p in raw_pours]
            if clip_box is not None:
                pour_geoms = [
                    _extract_polygonal(g.intersection(clip_box))
                    for g in pour_geoms
                    if not g.is_empty and g.intersects(clip_box)
                ]
            pour_geoms = [g for g in pour_geoms if not g.is_empty]
            if pour_geoms:
                p_minx = min(g.bounds[0] for g in pour_geoms)
                p_miny = min(g.bounds[1] for g in pour_geoms)
                p_maxx = max(g.bounds[2] for g in pour_geoms)
                p_maxy = max(g.bounds[3] for g in pour_geoms)
                layer_voids: list[BaseGeometry] = []
                for fvia in foreign_vias:
                    if fvia.start_layer in layer_idx_map and fvia.end_layer in layer_idx_map:
                        lo = min(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                        hi = max(layer_idx_map[fvia.start_layer], layer_idx_map[fvia.end_layer])
                        if lo <= l_i <= hi:
                            r_ap = (
                                max(0.5 * fvia.pad_mm, 0.5 * fvia.drill_mm) + antipad_clearance_mm
                            )
                            if (
                                p_minx - r_ap <= fvia.x_mm <= p_maxx + r_ap
                                and p_miny - r_ap <= fvia.y_mm <= p_maxy + r_ap
                            ):
                                layer_voids.append(Point(fvia.x_mm, fvia.y_mm).buffer(r_ap, 12))
                merged_pour = _extract_polygonal(unary_union(pour_geoms))
                if layer_voids and not merged_pour.is_empty:
                    merged_pour = _extract_polygonal(
                        merged_pour.difference(unary_union(layer_voids))
                    )
                if not merged_pour.is_empty:
                    polys.append(merged_pour)
        elif raw_pours:
            if clip_box is not None:
                for p in raw_pours:
                    g = _to_polygon_geom(p)
                    if not g.is_empty and g.intersects(clip_box):
                        clipped = _extract_polygonal(g.intersection(clip_box))
                        if not clipped.is_empty:
                            polys.append(clipped)
            else:
                polys.extend(raw_pours)

        traces: list[TraceSegment] = []
        for t in board.traces:
            if t.net == net and t.layer == layer.name:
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

        for pad in board.pads:
            if pad.net != net:
                continue
            on_this_layer = pad.layer == layer.name or (
                _is_multilayer_pad(pad, layer_idx_map) and l_i in (0, n_layers - 1)
            )
            if not on_this_layer:
                continue
            if clip_bounds_mm is not None:
                pm = max(pad.width_mm, pad.height_mm, 1.0)
                if not (
                    c_xmin - pm <= pad.x_mm <= c_xmax + pm
                    and c_ymin - pm <= pad.y_mm <= c_ymax + pm
                ):
                    continue
            polys.extend(
                pad.copper_polygons or ((pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),)
            )

        for via in net_vias:
            if via.start_layer in layer_idx_map and via.end_layer in layer_idx_map:
                lo = min(layer_idx_map[via.start_layer], layer_idx_map[via.end_layer])
                hi = max(layer_idx_map[via.start_layer], layer_idx_map[via.end_layer])
                if l_i in (lo, hi) and via.pad_mm > 0.0:
                    polys.append((via.x_mm, via.y_mm, 0.5 * via.pad_mm))

        layer_specs.append(
            LayerCopperSpec(
                name=layer.name,
                thickness_m=layer.thickness_m,
                polygons=polys,
                traces=traces,
                antipads=(),
                z_mm=z_map.get(layer.name),
            )
        )

    return layer_specs, net_vias


def _pad_copper_layer(pad: Pad, layer_names: Sequence[str]) -> str:
    """Resolve a pad's layer name, mapping Multi-Layer/THT pads onto the top copper layer."""
    if pad.layer in layer_names:
        return pad.layer
    if layer_names and (pad.layer.strip().lower() in _MULTILAYER_NAMES or pad.drill_mm > 0.0):
        return layer_names[0]
    return pad.layer


def resolve_board_terminals(
    board: BoardGeometry,
    net: str,
    *,
    sources: Sequence[TerminalSpec] | None = None,
    sinks: Sequence[TerminalSpec] | None = None,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    v_source: float = 3.3,
    total_current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    layer_names: Sequence[str] = (),
) -> tuple[list[TerminalSpec], list[TerminalSpec], dict[str, float]]:
    """Resolve source and sink `TerminalSpec`s with per-component / per-pin current distribution.

    Supports three sink-distribution modes (in priority order):
    1. Explicit `sink_currents` (`{refdes: amps}` and/or `{"refdes.pin": amps}`).
       Each component's assigned current is distributed evenly across its own pads on *net*
       (with pin-level entries taking precedence). Any remaining unassigned `sink_refs`
       split `max(total_current_a - assigned, 0)` if `total_current_a` is provided.
    2. Relative `sink_weights` (`{refdes: weight}` and/or `{"refdes.pin": weight}`).
       Distributes `total_current_a` proportionally by component/pin weight, then splits
       each component's share evenly across its own pads on *net*.
    3. Fallback equal split across all matching sink pads when neither `sink_currents`
       nor `sink_weights` is given (100% backward compatible with existing behavior).

    Returns `(resolved_sources, resolved_sinks, component_currents_a)`.
    """
    copper_names = tuple(layer_names) or tuple(layer.name for layer in board.copper_layers())

    resolved_sources: list[TerminalSpec] = list(sources) if sources is not None else []
    if not resolved_sources and source_refs:
        src_ref_set = set(source_refs)
        for pad in board.pads:
            if pad.net == net and pad.refdes in src_ref_set:
                resolved_sources.append(
                    TerminalSpec(
                        name=f"{pad.refdes}.{pad.pin}",
                        layer=_pad_copper_layer(pad, copper_names),
                        region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                        voltage_v=v_source,
                    )
                )

    resolved_sinks: list[TerminalSpec] = list(sinks) if sinks is not None else []
    component_currents: dict[str, float] = {}

    if resolved_sinks:
        for term in resolved_sinks:
            ref = term.name.split(".", 1)[0] if "." in term.name else term.name
            if term.current_a is not None:
                component_currents[ref] = component_currents.get(ref, 0.0) + float(term.current_a)
        return resolved_sources, resolved_sinks, component_currents

    sc_clean: dict[str, float] = {}
    if sink_currents:
        for k, v in sink_currents.items():
            val = float(v)
            if val < 0.0:
                raise ValueError(f"sink_currents[{k!r}] must be non-negative, got {val}.")
            sc_clean[str(k)] = val

    sw_clean: dict[str, float] = {}
    if sink_weights:
        for k, v in sink_weights.items():
            val = float(v)
            if val < 0.0:
                raise ValueError(f"sink_weights[{k!r}] must be non-negative, got {val}.")
            sw_clean[str(k)] = val

    # Collect target sink refdes set from explicit sink_refs + keys in sink_currents/sink_weights.
    snk_ref_order: list[str] = list(dict.fromkeys(sink_refs))
    for key in list(sc_clean.keys()) + list(sw_clean.keys()):
        base_ref = key.split(".", 1)[0] if "." in key else key
        if base_ref not in snk_ref_order:
            snk_ref_order.append(base_ref)
    snk_ref_set = set(snk_ref_order)

    if not snk_ref_set:
        return resolved_sources, resolved_sinks, component_currents

    matching_pads = [p for p in board.pads if p.net == net and p.refdes in snk_ref_set]
    if not matching_pads:
        raise ValueError(f"No pads found on net {net!r} for sink_refs={list(snk_ref_order)}.")

    # Group matching pads by refdes preserving board order.
    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in matching_pads:
        pads_by_ref.setdefault(pad.refdes, []).append(pad)

    if sc_clean:
        # Mode 1: Explicit per-component / per-pin currents.
        pad_assigned: dict[int, float] = {}
        assigned_refs: set[str] = set()
        total_assigned = 0.0

        # Pin-level currents first ("U2.1").
        for idx, pad in enumerate(matching_pads):
            pin_key = f"{pad.refdes}.{pad.pin}"
            if pin_key in sc_clean:
                val = sc_clean[pin_key]
                pad_assigned[idx] = val
                total_assigned += val

        # Component-level currents ("U2") distributed evenly across that component's remaining pads.
        for ref in pads_by_ref:
            if ref in sc_clean:
                assigned_refs.add(ref)
                unassigned_idxs = [
                    idx
                    for idx, p in enumerate(matching_pads)
                    if p.refdes == ref and idx not in pad_assigned
                ]
                if unassigned_idxs:
                    per_pad = sc_clean[ref] / float(len(unassigned_idxs))
                    for idx in unassigned_idxs:
                        pad_assigned[idx] = per_pad
                    total_assigned += sc_clean[ref]

        # Remaining pads whose refdes had neither pin-level nor component-level current.
        unassigned_refs = [
            ref
            for ref in pads_by_ref
            if ref not in assigned_refs
            and any(
                idx not in pad_assigned for idx, p in enumerate(matching_pads) if p.refdes == ref
            )
        ]
        if unassigned_refs and total_current_a is not None:
            remaining_i = max(float(total_current_a) - total_assigned, 0.0)
            if remaining_i > 0.0:
                weights_rem = {ref: sw_clean.get(ref, 1.0) for ref in unassigned_refs}
                sum_w = sum(weights_rem.values())
                if sum_w > 0.0:
                    for ref in unassigned_refs:
                        ref_i = remaining_i * (weights_rem[ref] / sum_w)
                        rem_idxs = [
                            idx
                            for idx, p in enumerate(matching_pads)
                            if p.refdes == ref and idx not in pad_assigned
                        ]
                        if rem_idxs:
                            per_pad = ref_i / float(len(rem_idxs))
                            for idx in rem_idxs:
                                pad_assigned[idx] = per_pad

        for idx, pad in enumerate(matching_pads):
            cur = pad_assigned.get(idx, 0.0)
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=cur,
                )
            )
            component_currents[pad.refdes] = component_currents.get(pad.refdes, 0.0) + cur

    elif sw_clean:
        # Mode 2: Relative weights distributing total_current_a.
        if total_current_a is None:
            raise ValueError("total_current_a must be provided when using sink_weights.")
        total_i = float(total_current_a)

        # Support both pin-level and component-level weights cleanly.
        pad_weight: list[float] = []
        for pad in matching_pads:
            pin_key = f"{pad.refdes}.{pad.pin}"
            if pin_key in sw_clean:
                pad_weight.append(sw_clean[pin_key])
            else:
                comp_w = sw_clean.get(pad.refdes, 1.0)
                n_comp_pads = sum(
                    1 for p2 in pads_by_ref[pad.refdes] if f"{p2.refdes}.{p2.pin}" not in sw_clean
                )
                pad_weight.append(comp_w / float(max(n_comp_pads, 1)))

        sum_w = sum(pad_weight)
        if sum_w <= 0.0:
            raise ValueError("Sum of sink_weights across matching sink pads must be positive.")

        for pad, w in zip(matching_pads, pad_weight, strict=True):
            cur = total_i * (w / sum_w)
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=cur,
                )
            )
            component_currents[pad.refdes] = component_currents.get(pad.refdes, 0.0) + cur

    else:
        # Mode 3: Classic equal-split across all matching pads (100% backward compatible).
        if total_current_a is None:
            raise ValueError("total_current_a must be provided when using sink_refs.")
        per_pad_current = float(total_current_a) / float(len(matching_pads))
        for pad in matching_pads:
            resolved_sinks.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=_pad_copper_layer(pad, copper_names),
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=per_pad_current,
                )
            )
            component_currents[pad.refdes] = (
                component_currents.get(pad.refdes, 0.0) + per_pad_current
            )

    return resolved_sources, resolved_sinks, component_currents


@dataclass(slots=True)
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


@dataclass(slots=True)
class _CachedViaMeta:
    via: ViaSpec
    direction_sign: float
    total_barrel_m: float
    r_nom_20c: float
    segments: list[_CachedViaSegment]


class CachedDCIRModel:
    """Reusable rasterized 2.5D copper & FVM topology cache for fast temperature sweeps.

    Runs Shapely boolean operations, rasterization, via stencil extraction,
    and connected-component island detection ONCE. Subsequent calls to
    `solve_with_temperature(T_field)` only update copper conductivity
    `sigma(T) = sigma_0 / (1 + alpha * (T - T_ref))` and re-solve the SPD system.
    """

    def __init__(
        self,
        *,
        layer_names: tuple[str, ...],
        thicknesses_m: np.ndarray,
        layer_z_mm: tuple[float, ...],
        x_coords_mm: np.ndarray,
        y_coords_mm: np.ndarray,
        dx_mm: float,
        dy_mm: float,
        copper_mask: np.ndarray,
        active_mask: np.ndarray,
        copper_coords: np.ndarray,
        active_copper_flags: np.ndarray,
        cell_id: np.ndarray,
        island_count: int,
        island_cell_count: int,
        src_cell_ids: np.ndarray,
        is_dirichlet_cell: np.ndarray,
        dirichlet_val_cell: np.ndarray,
        source_voltages: list[float],
        unknown_cell_ids: np.ndarray,
        unknown_idx: np.ndarray,
        base_rhs: np.ndarray,
        active_sink_entries: list[tuple[TerminalSpec, int, np.ndarray]],
        skipped_sinks: tuple[str, ...],
        current_scale: float,
        total_sink_current: float,
        u_x: np.ndarray,
        v_x: np.ndarray,
        geom_x: np.ndarray,
        u_y: np.ndarray,
        v_y: np.ndarray,
        geom_y: np.ndarray,
        u_via: np.ndarray,
        v_via: np.ndarray,
        via_meta: list[_CachedViaMeta],
        default_solver: str,
        amg_threshold: int,
        default_top_n_hotspots: int,
        min_hotspot_separation_mm: float,
        conductance_scale: np.ndarray | None = None,
    ) -> None:
        self.layer_names = layer_names
        self.thicknesses_m = thicknesses_m
        self.layer_z_mm = layer_z_mm
        self.x_coords_mm = x_coords_mm
        self.y_coords_mm = y_coords_mm
        self.dx_mm = dx_mm
        self.dy_mm = dy_mm
        self.dx_m = mm_to_m(dx_mm)
        self.dy_m = mm_to_m(dy_mm)
        self.copper_mask = copper_mask
        self.active_mask = active_mask
        self.copper_coords = copper_coords
        self.active_copper_flags = active_copper_flags
        self.cell_id = cell_id
        self.n_layers, self.ny, self.nx = copper_mask.shape
        self.n_copper = len(copper_coords)
        self.n_active = int(np.count_nonzero(active_copper_flags))
        self.island_count = island_count
        self.island_cell_count = island_cell_count

        self.src_cell_ids = src_cell_ids
        self.is_dirichlet_cell = is_dirichlet_cell
        self.dirichlet_val_cell = dirichlet_val_cell
        self.source_voltages = source_voltages
        self.v_ref = max(source_voltages)
        self.unknown_cell_ids = unknown_cell_ids
        self.unknown_idx = unknown_idx
        self.n_unknown = len(unknown_cell_ids)
        self.base_rhs = base_rhs

        self.active_sink_entries = active_sink_entries
        self.skipped_sinks = skipped_sinks
        self.current_scale = current_scale
        self.total_sink_current = total_sink_current

        self.u_x = u_x
        self.v_x = v_x
        self.geom_x = geom_x
        self.u_y = u_y
        self.v_y = v_y
        self.geom_y = geom_y
        self.u_via = u_via
        self.v_via = v_via
        self.via_meta = via_meta

        self.default_solver = default_solver
        self.amg_threshold = amg_threshold
        self.default_top_n_hotspots = default_top_n_hotspots
        self.min_hotspot_separation_mm = min_hotspot_separation_mm
        self.conductance_scale = conductance_scale

        # Precompute invariant active-edge indexing and SPD matrix sparsity pattern!
        self.all_u = np.concatenate([u_x, u_y, u_via])
        self.all_v = np.concatenate([v_x, v_y, v_via])
        self.n_inplane_edges = len(u_x) + len(u_y)

        self.edge_active = active_copper_flags[self.all_u] & active_copper_flags[self.all_v]
        self.eu = self.all_u[self.edge_active]
        self.ev = self.all_v[self.edge_active]

        iu = unknown_idx[self.eu]
        iv = unknown_idx[self.ev]

        self.both_unk = (iu >= 0) & (iv >= 0)
        self.uu = iu[self.both_unk]
        self.vv = iv[self.both_unk]

        self.u_unk_v_dir = (iu >= 0) & (iv < 0)
        self.iu_vdir = iu[self.u_unk_v_dir]
        self.ev_vdir_val = dirichlet_val_cell[self.ev[self.u_unk_v_dir]]

        self.v_unk_u_dir = (iv >= 0) & (iu < 0)
        self.iv_udir = iv[self.v_unk_u_dir]
        self.eu_udir_val = dirichlet_val_cell[self.eu[self.v_unk_u_dir]]

        self.mat_rows = np.concatenate(
            [np.arange(self.n_unknown, dtype=np.int64), self.uu, self.vv]
        )
        self.mat_cols = np.concatenate(
            [np.arange(self.n_unknown, dtype=np.int64), self.vv, self.uu]
        )

        self.src_out_u = is_dirichlet_cell[self.eu] & (~is_dirichlet_cell[self.ev])
        self.src_out_v = is_dirichlet_cell[self.ev] & (~is_dirichlet_cell[self.eu])

        self.inplane_act_mask = self.edge_active[: self.n_inplane_edges]
        self.eu_in = self.all_u[: self.n_inplane_edges][self.inplane_act_mask]
        self.ev_in = self.all_v[: self.n_inplane_edges][self.inplane_act_mask]

        # Precompute active cell masks for vectorized current density |J|.
        self.valid_dx = active_mask[:, :, :-1] & active_mask[:, :, 1:]
        self.valid_dy = active_mask[:, :-1, :] & active_mask[:, 1:, :]
        self.jx_cnt = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.int8)
        if np.any(self.valid_dx):
            vx_i8 = self.valid_dx.astype(np.int8)
            self.jx_cnt[:, :, :-1] += vx_i8
            self.jx_cnt[:, :, 1:] += vx_i8
        self.jy_cnt = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.int8)
        if np.any(self.valid_dy):
            vy_i8 = self.valid_dy.astype(np.int8)
            self.jy_cnt[:, :-1, :] += vy_i8
            self.jy_cnt[:, 1:, :] += vy_i8
        self.jx_denom = np.maximum(self.jx_cnt, 1).astype(np.float64)
        self.jy_denom = np.maximum(self.jy_cnt, 1).astype(np.float64)

        self._rho_20c = copper_resistivity(20.0)
        self._spd_solver = _CachedSpdFactorSolver()

    @classmethod
    def from_specs(
        cls,
        layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
        sources: Sequence[TerminalSpec],
        sinks: Sequence[TerminalSpec],
        vias: Sequence[ViaSpec | Via] = (),
        *,
        dx_mm: float = 0.5,
        dy_mm: float = 0.5,
        bounds_mm: tuple[float, float, float, float] | None = None,
        default_board_thickness_mm: float = 1.6,
        top_n_hotspots: int = 10,
        min_hotspot_separation_mm: float | None = None,
        max_grid_cells: int = 500_000,
        auto_coarsen: bool = False,
        solver: str = "auto",
        amg_threshold: int = 4_000,
        trace_cap_style: str = "round",
        ignore_disconnected_sinks: bool = False,
    ) -> CachedDCIRModel:
        """Build a cached 2.5D FVM model from layer specs, terminals, and vias."""
        if not layers:
            raise ValueError("At least one copper layer is required.")
        if not sources:
            raise ValueError("At least one voltage source terminal is required.")
        if not sinks:
            raise ValueError("At least one current sink terminal is required.")
        if dx_mm <= 0.0 or dy_mm <= 0.0:
            raise ValueError("Grid spacing dx_mm and dy_mm must be positive.")
        if max_grid_cells <= 0:
            raise ValueError("max_grid_cells must be positive.")
        if solver not in {"auto", "spsolve", "pyamg"}:
            raise ValueError(f"Unsupported solver mode: {solver!r}")

        layer_specs = [_coerce_layer_spec(spec) for spec in layers]
        layer_names = tuple(spec.name for spec in layer_specs)
        if len(set(layer_names)) != len(layer_names):
            raise ValueError("Copper layer names must be unique.")
        layer_index = {name: i for i, name in enumerate(layer_names)}
        n_layers = len(layer_specs)

        for spec in layer_specs:
            if spec.thickness_m <= 0.0:
                raise ValueError(f"Layer {spec.name!r} thickness_m must be positive.")

        layer_z_mm = _resolve_layer_z_mm(layer_specs, default_board_thickness_mm)
        via_specs = [_coerce_via_spec(v, i) for i, v in enumerate(vias)]

        has_direct_masks = all(spec.copper_mask is not None for spec in layer_specs)
        layer_geoms: list[BaseGeometry] = []
        layer_antipad_geoms: list[BaseGeometry] = []
        layer_small_polys: list[list[BaseGeometry]] = []
        # Traces up to a few cells wide rasterize to a whole number of cell rows; keep their real
        # outlines and centrelines so edge conductance can be scaled to the true copper width.
        layer_narrow_traces: list[list[tuple[BaseGeometry, BaseGeometry, float, float, float]]] = []
        layer_wide_parts: list[list[BaseGeometry]] = []
        narrow_limit_mm = _WIDTH_SCALED_TRACE_CELLS * min(dx_mm, dy_mm)
        if not has_direct_masks:
            for spec in layer_specs:
                parts: list[BaseGeometry] = []
                poly_geoms: list[BaseGeometry] = []
                narrow_geoms: list[tuple[BaseGeometry, BaseGeometry, float, float, float]] = []
                wide_geoms: list[BaseGeometry] = []
                for p in spec.polygons:
                    g = _to_polygon_geom(p)
                    if not g.is_empty:
                        parts.append(g)
                        poly_geoms.append(g)
                        wide_geoms.append(g)
                for t in spec.traces:
                    g = _trace_to_polygon(t, cap_style=trace_cap_style)
                    if not g.is_empty:
                        parts.append(g)
                        width = _trace_width_mm(t)
                        ends = _trace_endpoints(t)
                        if width is not None and ends is not None and 0.0 < width < narrow_limit_mm:
                            (x0, y0), (x1, y1) = ends
                            narrow_geoms.append(
                                (g, LineString(ends), abs(x1 - x0), abs(y1 - y0), width)
                            )
                        else:
                            wide_geoms.append(g)
                layer_narrow_traces.append(narrow_geoms)
                layer_wide_parts.append(wide_geoms)
                copper_geom = _extract_polygonal(unary_union(parts)) if parts else Polygon()

                antipad_union: BaseGeometry = Polygon()
                if spec.antipads:
                    voids = [_to_polygon_geom(ap) for ap in spec.antipads]
                    voids = [v for v in voids if not v.is_empty]
                    if voids:
                        antipad_union = _extract_polygonal(unary_union(voids))
                        if not copper_geom.is_empty and not antipad_union.is_empty:
                            copper_geom = _extract_polygonal(copper_geom.difference(antipad_union))

                layer_geoms.append(copper_geom)
                layer_antipad_geoms.append(antipad_union)
                layer_small_polys.append(poly_geoms)

        if has_direct_masks:
            first_mask = np.asarray(layer_specs[0].copper_mask, dtype=bool)
            if first_mask.ndim != 2:
                raise ValueError("Direct copper_mask must be a 2D boolean array.")
            ny, nx = first_mask.shape
            total_cells = n_layers * ny * nx
            if total_cells > max_grid_cells:
                raise ValueError(
                    f"Grid size {n_layers}x{ny}x{nx}={total_cells} exceeds max_grid_cells="
                    f"{max_grid_cells}."
                )
            xmin, ymin = (bounds_mm[0], bounds_mm[1]) if bounds_mm is not None else (0.0, 0.0)
            x_coords_mm = xmin + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
            y_coords_mm = ymin + (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm
            copper_mask = np.stack(
                [np.asarray(spec.copper_mask, dtype=bool) for spec in layer_specs],
                axis=0,
            )
        else:
            if bounds_mm is None:
                non_empty = [g for g in layer_geoms if not g.is_empty]
                if not non_empty:
                    raise ValueError("No valid copper geometry found on any layer.")
                all_bounds = [g.bounds for g in non_empty]
                xmin = min(b[0] for b in all_bounds)
                ymin = min(b[1] for b in all_bounds)
                xmax = max(b[2] for b in all_bounds)
                ymax = max(b[3] for b in all_bounds)
            else:
                xmin, ymin, xmax, ymax = (float(v) for v in bounds_mm)
                if xmax <= xmin or ymax <= ymin:
                    raise ValueError("bounds_mm must satisfy xmax > xmin and ymax > ymin.")

            span_x = max(xmax - xmin, dx_mm)
            span_y = max(ymax - ymin, dy_mm)
            nx = max(1, int(math.ceil(span_x / dx_mm - 1.0e-9)))
            ny = max(1, int(math.ceil(span_y / dy_mm - 1.0e-9)))
            total_cells = n_layers * ny * nx

            if total_cells > max_grid_cells:
                if not auto_coarsen:
                    scale = math.sqrt(total_cells / float(max_grid_cells))
                    raise ValueError(
                        f"Grid size {n_layers}x{ny}x{nx}={total_cells} exceeds max_grid_cells="
                        f"{max_grid_cells}. Increase dx_mm/dy_mm (suggested >= "
                        f"{dx_mm * scale:.3f} mm) or set auto_coarsen=True."
                    )
                scale = math.sqrt(total_cells / float(max_grid_cells)) * 1.02
                dx_mm = float(dx_mm * scale)
                dy_mm = float(dy_mm * scale)
                nx = max(1, int(math.ceil(span_x / dx_mm - 1.0e-9)))
                ny = max(1, int(math.ceil(span_y / dy_mm - 1.0e-9)))

            x_coords_mm = xmin + (np.arange(nx, dtype=np.float64) + 0.5) * dx_mm
            y_coords_mm = ymin + (np.arange(ny, dtype=np.float64) + 0.5) * dy_mm
            copper_mask = np.zeros((n_layers, ny, nx), dtype=bool)
            small_x = 2.0 * dx_mm
            small_y = 2.0 * dy_mm
            for l_idx, (spec, geom, ap_geom, raw_polys) in enumerate(
                zip(
                    layer_specs,
                    layer_geoms,
                    layer_antipad_geoms,
                    layer_small_polys,
                    strict=True,
                )
            ):
                if not geom.is_empty:
                    copper_mask[l_idx] = _rasterize_geometry(
                        geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm
                    )
                for p_geom in raw_polys:
                    p_minx, p_miny, p_maxx, p_maxy = p_geom.bounds
                    if (p_maxx - p_minx) < small_x or (p_maxy - p_miny) < small_y:
                        p_eff = (
                            _extract_polygonal(p_geom.difference(ap_geom))
                            if not ap_geom.is_empty and p_geom.intersects(ap_geom)
                            else p_geom
                        )
                        if not p_eff.is_empty:
                            _rasterize_part_boxes(
                                p_eff, copper_mask[l_idx], x_coords_mm, y_coords_mm, dx_mm, dy_mm
                            )
                if spec.traces:
                    trace_mask = np.zeros((ny, nx), dtype=bool)
                    for tr in spec.traces:
                        _rasterize_trace_supercover(
                            tr, trace_mask, x_coords_mm, y_coords_mm, dx_mm, dy_mm
                        )
                    if not ap_geom.is_empty:
                        ap_mask = _rasterize_geometry(
                            ap_geom, x_coords_mm, y_coords_mm, dx_mm, dy_mm
                        )
                        trace_mask &= ~ap_mask
                    copper_mask[l_idx] |= trace_mask

        if not np.any(copper_mask):
            raise ValueError("Rasterized copper mask is empty on all layers.")

        source_mask = np.zeros((n_layers, ny, nx), dtype=bool)
        source_voltage_map = np.full((n_layers, ny, nx), np.nan, dtype=np.float64)
        source_voltages: list[float] = []

        for term in sources:
            if term.layer not in layer_index:
                raise ValueError(
                    f"Source terminal {term.name!r} references unknown layer {term.layer!r}."
                )
            if term.voltage_v is None:
                raise ValueError(f"Source terminal {term.name!r} must specify voltage_v.")
            l_idx = layer_index[term.layer]
            t_mask = _terminal_to_mask(term.region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
            overlap = t_mask & copper_mask[l_idx]
            if not np.any(overlap):
                raise ValueError(
                    f"Source terminal {term.name!r} on layer {term.layer!r} "
                    "does not overlap copper."
                )
            source_mask[l_idx] |= overlap
            source_voltage_map[l_idx, overlap] = float(term.voltage_v)
            source_voltages.append(float(term.voltage_v))

        sink_entries: list[tuple[TerminalSpec, int, np.ndarray]] = []
        for term in sinks:
            if term.layer not in layer_index:
                raise ValueError(
                    f"Sink terminal {term.name!r} references unknown layer {term.layer!r}."
                )
            if term.current_a is None:
                raise ValueError(f"Sink terminal {term.name!r} must specify current_a.")
            l_idx = layer_index[term.layer]
            t_mask = _terminal_to_mask(term.region, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
            overlap = t_mask & copper_mask[l_idx]
            if not np.any(overlap):
                raise ValueError(
                    f"Sink terminal {term.name!r} on layer {term.layer!r} does not overlap copper."
                )
            if np.any(overlap & source_mask[l_idx]):
                raise ValueError(
                    f"Sink terminal {term.name!r} overlaps a source terminal "
                    f"on layer {term.layer!r}."
                )
            sink_entries.append((term, l_idx, overlap))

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
        if not has_direct_masks and any(layer_narrow_traces):
            cell_frac = _sub_cell_copper_fraction(
                copper_mask,
                layer_narrow_traces,
                layer_wide_parts,
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
            )
            if cell_frac is not None:
                conductance_scale = cell_frac
                frac_flat = cell_frac[copper_mask]
                fu, fv = frac_flat[u_x], frac_flat[v_x]
                geom_x = geom_x * (2.0 * fu * fv / (fu + fv))
                fu, fv = frac_flat[u_y], frac_flat[v_y]
                geom_y = geom_y * (2.0 * fu * fv / (fu + fv))

        via_u_list: list[int] = []
        via_v_list: list[int] = []
        via_meta: list[_CachedViaMeta] = []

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
            c_center = int(np.clip(np.argmin(np.abs(x_coords_mm - via.x_mm)), 0, nx - 1))
            r_center = int(np.clip(np.argmin(np.abs(y_coords_mm - via.y_mm)), 0, ny - 1))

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
                    if (dx_box * dx_box + dy_box * dy_box) <= rad_sq or (
                        rr == r_center and cc == c_center
                    ):
                        cand_cells.append((rr, cc))

            layer_cells: dict[int, list[tuple[int, int]]] = {}
            for l_idx in range(i_lo, i_hi + 1):
                hits = [(rr, cc) for (rr, cc) in cand_cells if copper_mask[l_idx, rr, cc]]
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
                    edge_start = len(via_u_list)
                    seg_u_list: list[int] = []
                    seg_v_list: list[int] = []
                    for ca, cb in pairs:
                        u_c = int(cell_id[l_a, ca[0], ca[1]])
                        v_c = int(cell_id[l_b, cb[0], cb[1]])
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
                    segments=segments_info,
                )
            )

        u_via = np.array(via_u_list, dtype=np.int64)
        v_via = np.array(via_v_list, dtype=np.int64)

        all_u = np.concatenate([u_x, u_y, u_via])
        all_v = np.concatenate([v_x, v_y, v_via])
        adj_rows = np.concatenate([all_u, all_v])
        adj_cols = np.concatenate([all_v, all_u])
        adj_data = np.ones(len(adj_rows), dtype=np.int8)
        adj = coo_matrix((adj_data, (adj_rows, adj_cols)), shape=(n_copper, n_copper)).tocsr()
        n_comp, labels = connected_components(adj, directed=False)

        src_cell_ids = cell_id[source_mask]
        active_labels = set(int(labels[cid]) for cid in src_cell_ids)
        island_count = int(n_comp - len(active_labels))

        active_copper_flags = np.isin(labels, list(active_labels))
        active_mask = np.zeros((n_layers, ny, nx), dtype=bool)
        active_coords = copper_coords[active_copper_flags]
        active_mask[active_coords[:, 0], active_coords[:, 1], active_coords[:, 2]] = True

        n_active = int(len(active_coords))
        island_cell_count = int(n_copper - n_active)

        cell_current_inj = np.zeros(n_copper, dtype=np.float64)
        active_sink_entries: list[tuple[TerminalSpec, int, np.ndarray]] = []
        skipped_sinks: list[str] = []
        requested_sink_current = sum(float(term.current_a) for term, _, _ in sink_entries)

        for term, l_idx, overlap in sink_entries:
            act_overlap = overlap & active_mask[l_idx]
            n_sink_cells = int(np.count_nonzero(act_overlap))
            if n_sink_cells == 0:
                if ignore_disconnected_sinks:
                    skipped_sinks.append(term.name)
                    continue
                raise ValueError(
                    f"Sink terminal {term.name!r} on layer {term.layer!r} is electrically "
                    "disconnected from all voltage sources."
                )
            active_sink_entries.append((term, l_idx, act_overlap))

        if not active_sink_entries:
            raise ValueError(
                "All sink terminals are electrically disconnected from voltage sources."
            )

        connected_sink_current = sum(float(term.current_a) for term, _, _ in active_sink_entries)
        if skipped_sinks and abs(connected_sink_current) > 0.0:
            current_scale = requested_sink_current / connected_sink_current
        else:
            current_scale = 1.0

        for term, l_idx, act_overlap in active_sink_entries:
            n_sink_cells = int(np.count_nonzero(act_overlap))
            sink_cids = cell_id[l_idx, act_overlap]
            cell_current_inj[sink_cids] -= (float(term.current_a) * current_scale) / float(
                n_sink_cells
            )

        is_dirichlet_cell = np.zeros(n_copper, dtype=bool)
        is_dirichlet_cell[src_cell_ids] = True
        dirichlet_val_cell = np.zeros(n_copper, dtype=np.float64)
        dirichlet_val_cell[src_cell_ids] = source_voltage_map[source_mask]

        unknown_mask_1d = active_copper_flags & (~is_dirichlet_cell)
        unknown_cell_ids = np.flatnonzero(unknown_mask_1d)
        n_unknown = len(unknown_cell_ids)
        unknown_idx = np.full(n_copper, -1, dtype=np.int64)
        unknown_idx[unknown_cell_ids] = np.arange(n_unknown, dtype=np.int64)

        base_rhs = cell_current_inj[unknown_cell_ids].copy()
        total_sink_current = sum(
            float(term.current_a) * current_scale for term, _, _ in active_sink_entries
        )
        min_sep = (
            float(min_hotspot_separation_mm)
            if min_hotspot_separation_mm is not None
            else max(2.0 * max(dx_mm, dy_mm), 1.0)
        )

        return cls(
            layer_names=layer_names,
            thicknesses_m=thicknesses_m,
            layer_z_mm=layer_z_mm,
            x_coords_mm=x_coords_mm,
            y_coords_mm=y_coords_mm,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            copper_mask=copper_mask,
            active_mask=active_mask,
            copper_coords=copper_coords,
            active_copper_flags=active_copper_flags,
            cell_id=cell_id,
            island_count=island_count,
            island_cell_count=island_cell_count,
            src_cell_ids=src_cell_ids,
            is_dirichlet_cell=is_dirichlet_cell,
            dirichlet_val_cell=dirichlet_val_cell,
            source_voltages=source_voltages,
            unknown_cell_ids=unknown_cell_ids,
            unknown_idx=unknown_idx,
            base_rhs=base_rhs,
            active_sink_entries=active_sink_entries,
            skipped_sinks=tuple(skipped_sinks),
            current_scale=current_scale,
            total_sink_current=total_sink_current,
            u_x=u_x,
            v_x=v_x,
            geom_x=geom_x,
            u_y=u_y,
            v_y=v_y,
            geom_y=geom_y,
            u_via=u_via,
            v_via=v_via,
            via_meta=via_meta,
            default_solver=solver,
            amg_threshold=amg_threshold,
            default_top_n_hotspots=top_n_hotspots,
            min_hotspot_separation_mm=min_sep,
            conductance_scale=conductance_scale,
        )

    @classmethod
    def from_board(
        cls,
        board: BoardGeometry,
        net: str,
        sources: Sequence[TerminalSpec] | None = None,
        sinks: Sequence[TerminalSpec] | None = None,
        *,
        source_refs: Sequence[str] = (),
        sink_refs: Sequence[str] = (),
        v_source: float = 3.3,
        total_current_a: float | None = None,
        sink_currents: Mapping[str, float] | None = None,
        sink_weights: Mapping[str, float] | None = None,
        dx_mm: float = 0.5,
        dy_mm: float = 0.5,
        bounds_mm: tuple[float, float, float, float] | None = None,
        subtract_foreign_via_antipads: bool = True,
        antipad_clearance_mm: float = 0.1,
        default_board_thickness_mm: float = 1.6,
        top_n_hotspots: int = 10,
        max_grid_cells: int = 500_000,
        auto_coarsen: bool = False,
        solver: str = "auto",
        ignore_disconnected_sinks: bool = False,
    ) -> CachedDCIRModel:
        """Build a cached 2.5D FVM model directly from a `BoardGeometry`."""
        layer_specs, net_vias = build_board_layer_specs(
            board,
            net,
            subtract_foreign_via_antipads=subtract_foreign_via_antipads,
            antipad_clearance_mm=antipad_clearance_mm,
            default_board_thickness_mm=default_board_thickness_mm,
        )
        layer_names = tuple(spec.name for spec in layer_specs)
        resolved_sources, resolved_sinks, _ = resolve_board_terminals(
            board,
            net,
            sources=sources,
            sinks=sinks,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=v_source,
            total_current_a=total_current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            layer_names=layer_names,
        )
        return cls.from_specs(
            layers=layer_specs,
            sources=resolved_sources,
            sinks=resolved_sinks,
            vias=net_vias,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            bounds_mm=bounds_mm,
            default_board_thickness_mm=default_board_thickness_mm,
            top_n_hotspots=top_n_hotspots,
            max_grid_cells=max_grid_cells,
            auto_coarsen=auto_coarsen,
            solver=solver,
            ignore_disconnected_sinks=ignore_disconnected_sinks,
        )

    def _prepare_temp_field(self, temp_c: float | np.ndarray) -> np.ndarray:
        if np.ndim(temp_c) == 0:
            return np.full((self.n_layers, self.ny, self.nx), float(temp_c), dtype=np.float64)
        temp_field = np.asarray(temp_c, dtype=np.float64)
        if temp_field.shape != (self.n_layers, self.ny, self.nx):
            raise ValueError(
                f"temp_c array shape {temp_field.shape} does not match grid "
                f"{(self.n_layers, self.ny, self.nx)}."
            )
        return temp_field

    def update_sigma(
        self,
        temp_c: float | np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[list[float]]]:
        """Recompute temperature-dependent conductivity & edge conductances without re-meshing."""
        temp_field = self._prepare_temp_field(temp_c)
        sigma_field = 1.0 / (self._rho_20c * (1.0 + CU_ALPHA_20C * (temp_field - 20.0)))
        sigma_flat = sigma_field[self.copper_mask]
        if np.any(sigma_flat <= 0.0):
            raise ValueError("Invalid temperature field produced non-positive copper conductivity.")

        s_x1 = sigma_flat[self.u_x]
        s_x2 = sigma_flat[self.v_x]
        g_x = ((2.0 * s_x1 * s_x2) / (s_x1 + s_x2)) * self.geom_x

        s_y1 = sigma_flat[self.u_y]
        s_y2 = sigma_flat[self.v_y]
        g_y = ((2.0 * s_y1 * s_y2) / (s_y1 + s_y2)) * self.geom_y

        temp_flat = temp_field[self.copper_mask]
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

        return sigma_field, g_x, g_y, g_via, via_seg_r

    def solve_with_temperature(
        self,
        temp_c: float | np.ndarray = 25.0,
        *,
        solver: str | None = None,
        top_n_hotspots: int | None = None,
    ) -> DcIr25DResult:
        """Assemble temperature-updated SPD conductance matrix and solve fast."""
        temp_field = self._prepare_temp_field(temp_c)
        sigma_field, g_x, g_y, g_via, via_seg_r = self.update_sigma(temp_field)

        all_g = np.concatenate([g_x, g_y, g_via])
        eg = all_g[self.edge_active]

        rhs = self.base_rhs.copy()
        diag = np.zeros(self.n_unknown, dtype=np.float64)

        gg = eg[self.both_unk]
        if len(gg) > 0:
            np.add.at(diag, self.uu, gg)
            np.add.at(diag, self.vv, gg)

        if np.any(self.u_unk_v_dir):
            eg_vd = eg[self.u_unk_v_dir]
            np.add.at(diag, self.iu_vdir, eg_vd)
            np.add.at(rhs, self.iu_vdir, eg_vd * self.ev_vdir_val)

        if np.any(self.v_unk_u_dir):
            eg_ud = eg[self.v_unk_u_dir]
            np.add.at(diag, self.iv_udir, eg_ud)
            np.add.at(rhs, self.iv_udir, eg_ud * self.eu_udir_val)

        mat_vals = np.concatenate([diag, -gg, -gg])
        mat_csr = coo_matrix(
            (mat_vals, (self.mat_rows, self.mat_cols)),
            shape=(self.n_unknown, self.n_unknown),
        ).tocsr()

        sol_unknown, solver_used, residual_norm = self._spd_solver.solve(
            mat_csr,
            rhs,
            solver=solver or self.default_solver,
            amg_threshold=self.amg_threshold,
        )

        cell_voltage = np.full(self.n_copper, np.nan, dtype=np.float64)
        cell_voltage[self.src_cell_ids] = self.dirichlet_val_cell[self.src_cell_ids]
        cell_voltage[self.unknown_cell_ids] = sol_unknown

        voltage_v = np.full((self.n_layers, self.ny, self.nx), np.nan, dtype=np.float64)
        voltage_v[self.active_mask] = cell_voltage[self.active_copper_flags]

        edge_dv = cell_voltage[self.eu] - cell_voltage[self.ev]
        edge_power = eg * edge_dv * edge_dv
        total_joule_w = float(np.sum(edge_power))

        source_current_a = float(
            np.sum(
                eg[self.src_out_u]
                * (cell_voltage[self.eu[self.src_out_u]] - cell_voltage[self.ev[self.src_out_u]])
            )
            + np.sum(
                eg[self.src_out_v]
                * (cell_voltage[self.ev[self.src_out_v]] - cell_voltage[self.eu[self.src_out_v]])
            )
        )

        eg_in = all_g[: self.n_inplane_edges][self.inplane_act_mask]
        p_in = eg_in * (cell_voltage[self.eu_in] - cell_voltage[self.ev_in]) ** 2
        cell_joule = np.zeros(self.n_copper, dtype=np.float64)
        np.add.at(cell_joule, self.eu_in, 0.5 * p_in)
        np.add.at(cell_joule, self.ev_in, 0.5 * p_in)
        joule_power_map_w = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.float64)
        joule_power_map_w[self.copper_mask] = cell_joule

        for meta in self.via_meta:
            for seg in meta.segments:
                e0 = seg.edge_start
                e1 = seg.edge_end
                u_slice = self.u_via[e0:e1]
                v_slice = self.v_via[e0:e1]
                g_slice = g_via[e0:e1]
                both_act = self.active_copper_flags[u_slice] & self.active_copper_flags[v_slice]
                if not np.any(both_act):
                    continue
                inv_span = 1.0 / float(len(seg.traversed_layers))
                for u_c, v_c, g_c in zip(
                    u_slice[both_act], v_slice[both_act], g_slice[both_act], strict=True
                ):
                    p_edge = float(g_c * (cell_voltage[u_c] - cell_voltage[v_c]) ** 2)
                    ru, cu = int(self.copper_coords[u_c, 1]), int(self.copper_coords[u_c, 2])
                    rv, cv = int(self.copper_coords[v_c, 1]), int(self.copper_coords[v_c, 2])
                    for l_t in seg.traversed_layers:
                        joule_power_map_w[l_t, ru, cu] += 0.5 * p_edge * inv_span
                        joule_power_map_w[l_t, rv, cv] += 0.5 * p_edge * inv_span

        j_mag = np.full((self.n_layers, self.ny, self.nx), np.nan, dtype=np.float64)
        jx_sum = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.float64)
        if np.any(self.valid_dx):
            dv_x = voltage_v[:, :, 1:] - voltage_v[:, :, :-1]
            s_harm_x = (
                2.0
                * sigma_field[:, :, :-1]
                * sigma_field[:, :, 1:]
                / (sigma_field[:, :, :-1] + sigma_field[:, :, 1:])
            )
            jx_edge = np.where(self.valid_dx, -s_harm_x * dv_x / self.dx_m, 0.0)
            jx_sum[:, :, :-1] += jx_edge
            jx_sum[:, :, 1:] += jx_edge

        jy_sum = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.float64)
        if np.any(self.valid_dy):
            dv_y = voltage_v[:, 1:, :] - voltage_v[:, :-1, :]
            s_harm_y = (
                2.0
                * sigma_field[:, :-1, :]
                * sigma_field[:, 1:, :]
                / (sigma_field[:, :-1, :] + sigma_field[:, 1:, :])
            )
            jy_edge = np.where(self.valid_dy, -s_harm_y * dv_y / self.dy_m, 0.0)
            jy_sum[:, :-1, :] += jy_edge
            jy_sum[:, 1:, :] += jy_edge

        jx_cell = jx_sum / self.jx_denom
        jy_cell = jy_sum / self.jy_denom
        j_mag[self.active_mask] = (
            np.hypot(jx_cell[self.active_mask], jy_cell[self.active_mask]) * 1.0e-6
        )

        via_results: list[ViaCurrentResult] = []
        mean_t = float(np.mean(temp_field))
        for meta, seg_r_list in zip(self.via_meta, via_seg_r, strict=True):
            via = meta.via
            sign = meta.direction_sign
            seg_currents: dict[tuple[str, str], float] = {}
            via_power = 0.0
            total_r = 0.0
            connected = False

            for seg, r_seg in zip(meta.segments, seg_r_list, strict=True):
                e0 = seg.edge_start
                e1 = seg.edge_end
                u_slice = self.u_via[e0:e1]
                v_slice = self.v_via[e0:e1]
                g_slice = g_via[e0:e1]
                both_act = self.active_copper_flags[u_slice] & self.active_copper_flags[v_slice]
                if np.any(both_act):
                    connected = True
                    dv_s = cell_voltage[u_slice[both_act]] - cell_voltage[v_slice[both_act]]
                    i_seg = float(np.sum(g_slice[both_act] * dv_s)) * sign
                    p_seg = float(np.sum(g_slice[both_act] * dv_s * dv_s))
                else:
                    i_seg = 0.0
                    p_seg = 0.0
                key = (self.layer_names[seg.l_a], self.layer_names[seg.l_b])
                seg_currents[key] = i_seg
                via_power += p_seg
                total_r += r_seg

            if not meta.segments:
                total_r = meta.r_nom_20c * (1.0 + CU_ALPHA_20C * (mean_t - 20.0))

            peak_seg_current = (
                max(seg_currents.values(), key=lambda val: abs(val)) if seg_currents else 0.0
            )
            via_results.append(
                ViaCurrentResult(
                    via_id=via.via_id,
                    net=via.net,
                    x_mm=via.x_mm,
                    y_mm=via.y_mm,
                    start_layer=via.start_layer,
                    end_layer=via.end_layer,
                    drill_mm=via.drill_mm,
                    pad_mm=via.pad_mm,
                    plating_m=via.plating_m,
                    barrel_length_m=meta.total_barrel_m,
                    resistance_ohm=total_r,
                    current_a=float(peak_seg_current),
                    joule_power_w=float(via_power),
                    connected=connected,
                    segment_currents_a=seg_currents,
                )
            )

        v_ref = self.v_ref
        ir_drops = v_ref - voltage_v[self.active_mask]
        max_ir_drop_v = float(np.max(ir_drops))

        sink_voltages_v: dict[str, float] = {}
        comp_weighted_v: dict[str, float] = {}
        comp_weight_sum: dict[str, float] = {}
        comp_pad_v_sum: dict[str, float] = {}
        comp_pad_count: dict[str, int] = {}

        for term, l_idx, act_overlap in self.active_sink_entries:
            v_term = float(np.mean(voltage_v[l_idx, act_overlap]))
            sink_voltages_v[term.name] = v_term
            ref = term.name.split(".", 1)[0] if "." in term.name else term.name
            i_eff = abs(float(term.current_a) * self.current_scale)
            comp_weighted_v[ref] = comp_weighted_v.get(ref, 0.0) + i_eff * v_term
            comp_weight_sum[ref] = comp_weight_sum.get(ref, 0.0) + i_eff
            comp_pad_v_sum[ref] = comp_pad_v_sum.get(ref, 0.0) + v_term
            comp_pad_count[ref] = comp_pad_count.get(ref, 0) + 1

        component_ir_drops_mv: dict[str, float] = {}
        for ref in sorted(comp_pad_count):
            w_sum = comp_weight_sum[ref]
            v_comp = (
                comp_weighted_v[ref] / w_sum
                if w_sum > 0.0
                else comp_pad_v_sum[ref] / float(comp_pad_count[ref])
            )
            component_ir_drops_mv[ref] = float((v_ref - v_comp) * 1.0e3)

        if abs(self.total_sink_current) > 0.0:
            weighted_sink_v = (
                sum(
                    (float(term.current_a) * self.current_scale) * sink_voltages_v[term.name]
                    for term, _, _ in self.active_sink_entries
                )
                / self.total_sink_current
            )
            sink_avg_ir_drop_v = float(v_ref - weighted_sink_v)
            effective_r = float(total_joule_w / (self.total_sink_current * self.total_sink_current))
        else:
            sink_avg_ir_drop_v = 0.0
            effective_r = 0.0

        peak_j = float(np.nanmax(j_mag)) if np.any(np.isfinite(j_mag)) else 0.0
        hotspots = _extract_top_hotspots(
            layer_names=self.layer_names,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            j_mag=j_mag,
            voltage_v=voltage_v,
            joule_map_w=joule_power_map_w,
            v_ref=v_ref,
            top_n=self.default_top_n_hotspots if top_n_hotspots is None else top_n_hotspots,
            min_separation_mm=self.min_hotspot_separation_mm,
        )

        return DcIr25DResult(
            layer_names=self.layer_names,
            layer_thicknesses_m=tuple(float(t) for t in self.thicknesses_m),
            layer_z_mm=self.layer_z_mm,
            x_coords_mm=self.x_coords_mm,
            y_coords_mm=self.y_coords_mm,
            dx_mm=self.dx_mm,
            dy_mm=self.dy_mm,
            copper_mask=self.copper_mask,
            active_mask=self.active_mask,
            voltage_v=voltage_v,
            current_density_a_per_mm2=j_mag,
            joule_power_map_w=joule_power_map_w,
            max_ir_drop_v=max_ir_drop_v,
            sink_avg_ir_drop_v=sink_avg_ir_drop_v,
            effective_resistance_ohm=effective_r,
            total_current_a=float(self.total_sink_current),
            source_current_a=source_current_a,
            joule_power_w=total_joule_w,
            peak_current_density_a_per_mm2=peak_j,
            active_cell_count=self.n_active,
            island_count=self.island_count,
            island_cell_count=self.island_cell_count,
            via_currents=via_results,
            hotspots=hotspots,
            solver_used=solver_used,
            residual_norm=residual_norm,
            reference_voltage_v=v_ref,
            skipped_sinks=self.skipped_sinks,
            sink_voltages_v=sink_voltages_v,
            component_ir_drops_mv=component_ir_drops_mv,
            conductance_scale=self.conductance_scale,
        )


def solve_dc_ir_25d(
    layers: Sequence[LayerCopperSpec | Mapping[str, Any]],
    sources: Sequence[TerminalSpec],
    sinks: Sequence[TerminalSpec],
    vias: Sequence[ViaSpec | Via] = (),
    *,
    dx_mm: float = 0.5,
    dy_mm: float = 0.5,
    bounds_mm: tuple[float, float, float, float] | None = None,
    temp_c: float | np.ndarray = 25.0,
    default_board_thickness_mm: float = 1.6,
    top_n_hotspots: int = 10,
    min_hotspot_separation_mm: float | None = None,
    max_grid_cells: int = 500_000,
    auto_coarsen: bool = False,
    solver: str = "auto",
    amg_threshold: int = 4_000,
    trace_cap_style: str = "round",
    ignore_disconnected_sinks: bool = False,
) -> DcIr25DResult:
    """Solve coupled multi-layer 2.5D DC conduction with via barrels and island exclusion."""
    model = CachedDCIRModel.from_specs(
        layers=layers,
        sources=sources,
        sinks=sinks,
        vias=vias,
        dx_mm=dx_mm,
        dy_mm=dy_mm,
        bounds_mm=bounds_mm,
        default_board_thickness_mm=default_board_thickness_mm,
        top_n_hotspots=top_n_hotspots,
        min_hotspot_separation_mm=min_hotspot_separation_mm,
        max_grid_cells=max_grid_cells,
        auto_coarsen=auto_coarsen,
        solver=solver,
        amg_threshold=amg_threshold,
        trace_cap_style=trace_cap_style,
        ignore_disconnected_sinks=ignore_disconnected_sinks,
    )
    return model.solve_with_temperature(temp_c=temp_c)
