"""Budgeted, order-preserving raster kernels for the shared copper lattice.

Workers own disjoint output slices and private GEOS prepared predicates.
Coordinates are never rounded or clipped independently at tile seams.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from threading import local
from time import perf_counter
from typing import Any, TypeVar

import numpy as np
import shapely
from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep

from eprjphys.core.ir import Pad, TraceSegment
from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.progressive_hooks import check_solver_cancelled

_T = TypeVar("_T")
_R = TypeVar("_R")
_BATCH = 32768
_worker_plane = local()


@contextmanager
def geometry_stage(name: str, size: int) -> Iterator[None]:
    """One request-side span per build. Never log layer, net or geometry."""
    collector = get_active_timing_collector()
    span = collector.start_span(name) if collector else None
    start = perf_counter()
    failed = True
    try:
        yield
        failed = False
    finally:
        elapsed = span.end(failed=failed) if span else (perf_counter() - start) * 1e3
        tracker = get_telemetry_tracker()
        if tracker.is_enabled:
            tracker.track(
                name,
                surface="solver",
                properties={"items_bucket": bucket_count(size)},
                duration_ms=elapsed,
                status="error" if failed else "ok",
                error_code="GEOMETRY_FAILED" if failed else None,
            )


def geometry_map(fn: Callable[[_T], _R], jobs: Sequence[_T], *, parallel: bool = True) -> list[_R]:
    """Run independent GEOS/NumPy work; never create a pool in normal mode."""
    def checked(job: _T) -> _R:
        check_solver_cancelled()
        return fn(job)

    budget = current_performance_budget() if parallel and len(jobs) > 1 else None
    if budget is None or budget.cpu_threads <= 1 or getattr(_worker_plane, "in_pool", False):
        return [checked(job) for job in jobs]

    def run(job: _T) -> _R:
        # Context propagation must not let a layer worker spawn another pool.
        _worker_plane.in_pool = True
        return checked(job)

    with ThreadPoolExecutor(
        max_workers=min(len(jobs), budget.cpu_threads), thread_name_prefix="copper"
    ) as pool:
        futures = [pool.submit(copy_context().run, run, job) for job in jobs]
        return [future.result() for future in futures]


@dataclass(frozen=True, slots=True, init=False, eq=False)
class LayerSpatialIndex:
    """An immutable Shapely 2 snapshot. Query indices retain input numbering.

    For reference overlays, supply the merged plane and its get_parts() as
    the indexed geometries. Prepare a plane once for repeated
    exact predicates, not tens of thousands of boxes used only for filtering.
    """

    _tree: shapely.STRtree
    _plane_wkb: bytes | None
    _prepared: local

    def __init__(self, geometries: Sequence[BaseGeometry], *, plane: BaseGeometry | None = None):
        tree = shapely.STRtree(geometries)
        tree.geometries.setflags(write=False)
        object.__setattr__(self, "_tree", tree)
        object.__setattr__(self, "_prepared", local())
        object.__setattr__(self, "_plane_wkb", None if plane is None else shapely.to_wkb(plane))
        if plane is not None:
            prep(plane)
            self._prepared.plane = plane

    @property
    def geometries(self) -> np.ndarray:
        return self._tree.geometries

    def query(self, geometries: Any, predicate: str | None = None) -> np.ndarray:
        return self._tree.query(geometries, predicate=predicate)

    def intersects(self, geometries: np.ndarray) -> np.ndarray:
        hits = np.zeros(len(geometries), dtype=bool)
        source, _ = self.query(geometries, "intersects")
        hits[source] = True
        return hits

    def subtract_polygon_parts(self, geometries: np.ndarray) -> np.ndarray:
        """Subtract disjoint parts of an already-unioned polygon, locally.

        Rebuild only the subset of cutters each feature actually intersects.
        In particular a pad crossing a single hole never pays for a board-wide
        MultiPolygon overlay. Part order follows the source, not STRtree order.
        """
        result = geometries.copy()
        source, part = self.query(geometries, "intersects")
        if not len(source):
            return result
        order = np.lexsort((part, source))
        rows, first, counts = np.unique(source[order], return_index=True, return_counts=True)
        part = part[order]
        cutters = self.geometries[part[first]]
        multiple = counts > 1
        if np.any(multiple):
            hits = part[np.repeat(multiple, counts)]
            group = np.repeat(np.arange(multiple.sum()), counts[multiple])
            cutters[multiple] = shapely.multipolygons(self.geometries[hits], indices=group)
        result[rows] = shapely.difference(geometries[rows], cutters)
        return result

    def subtract_plane(self, lines: np.ndarray) -> np.ndarray:
        """Skip overlay for both disjoint and fully covered reference traces."""
        if self._plane_wkb is None:
            raise ValueError("A merged reference plane is required.")
        # Share the STRtree, not lazily mutated native prepared predicates.
        if hasattr(self._prepared, "plane"):
            plane = self._prepared.plane
        else:
            # Jobs are contiguous by plane/width. Keep only the last clone
            # per worker, not every board-sized clearance it ever visited.
            key, plane = getattr(_worker_plane, "last", (None, None))
            if key is not self._plane_wkb:
                plane = shapely.from_wkb(self._plane_wkb)
                prep(plane)
                _worker_plane.last = self._plane_wkb, plane
        result = lines.copy()
        source, _ = self.query(lines)
        candidates = np.unique(source)
        covered = shapely.covers(plane, lines[candidates])
        result[candidates[covered]] = None
        partial = candidates[~covered]
        if len(partial) and isinstance(plane, shapely.MultiPolygon):
            result[partial] = self.subtract_polygon_parts(lines[partial])
        elif len(partial):
            partial = partial[shapely.intersects(plane, lines[partial])]
            result[partial] = shapely.difference(lines[partial], plane)
        return result


def grid_windows(
    geometries: Sequence[BaseGeometry] | np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Padded, half-open pixel bounds, in the same order as the scalar rasterizer."""
    x0, y0 = float(x[0]) - dx * 0.5, float(y[0]) - dy * 0.5
    xmin, ymin, xmax, ymax = shapely.bounds(geometries).T
    return (
        np.clip(np.floor((ymin - y0) / dy).astype(np.intp) - 1, 0, len(y)),
        np.clip(np.ceil((ymax - y0) / dy).astype(np.intp) + 1, 0, len(y)),
        np.clip(np.floor((xmin - x0) / dx).astype(np.intp) - 1, 0, len(x)),
        np.clip(np.ceil((xmax - x0) / dx).astype(np.intp) + 1, 0, len(x)),
    )


def window_cells(
    r0: np.ndarray, r1: np.ndarray, c0: np.ndarray, c1: np.ndarray
) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Expand ragged boxes as bounded (part index, row, column) batches."""
    width = c1 - c0
    offsets = np.cumsum((r1 - r0) * width, dtype=np.int64)
    if offsets.size == 0:
        return
    for start in range(0, offsets[-1], _BATCH):
        flat = np.arange(start, min(start + _BATCH, offsets[-1]))
        part = np.searchsorted(offsets, flat, side="right")
        # Work backwards from each box end to avoid a second prefix array.
        dr, dc = np.divmod(offsets[part] - 1 - flat, width[part])
        yield part, r1[part] - 1 - dr, c1[part] - 1 - dc


def rasterize_small_parts(
    parts: np.ndarray, mask: np.ndarray, x: np.ndarray, y: np.ndarray, dx: float, dy: float
) -> None:
    """Four-corner box test with whole-part (not per-tile) fallback semantics."""
    if not len(parts):
        return
    windows = grid_windows(parts, x, y, dx, dy)
    r0, r1, c0, c1 = windows
    positive = shapely.area(parts) > 0
    done = (r0 >= r1) | (c0 >= c1)
    for shrink in (min(dx, dy) * 1.0e-4, -1.0e-9):
        active = np.flatnonzero(~done & positive if shrink > 0 else ~done)
        for part_ids, r, c in window_cells(*(a[active] for a in windows)):
            ix = active[part_ids]
            xx, yy = x[c], y[r]
            boxes = shapely.box(
                xx - dx * 0.5 + shrink,
                yy - dy * 0.5 + shrink,
                xx + dx * 0.5 - shrink,
                yy + dy * 0.5 - shrink,
            )
            hits = shapely.intersects(parts[ix], boxes)
            mask[r[hits], c[hits]] = True
            done[ix[hits]] = True
    for part in parts[~done & positive]:
        point = part.representative_point()
        mask[np.argmin(abs(y - point.y)), np.argmin(abs(x - point.x))] = True


def small_parts(geometries: np.ndarray, dx: float, dy: float) -> np.ndarray:
    if not len(geometries):
        return geometries
    xmin, ymin, xmax, ymax = shapely.bounds(geometries).T
    w = xmax - xmin
    h = ymax - ymin
    area = shapely.area(geometries)
    # Include skinny/rotated SMD pads (e.g. 45°-rotated LQFP leads) whose
    # axis-aligned bbox exceeds 2*dx while their true cross-section < 2*min(dx,dy).
    thin_rotated = area < (2.0 * min(dx, dy) * (1.0 - 1.0e-9)) * np.maximum(w, h)
    return geometries[
        ~shapely.is_empty(geometries)
        & ((w < 2 * dx) | (h < 2 * dy) | (area == 0) | thin_rotated)
    ]


def rasterize_layers_parallel(
    layer_geoms: Sequence[BaseGeometry],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    tile_size: int = 256,
) -> np.ndarray:
    """Sample cleaned copper layers by disjoint tiles, preserving thin islands."""
    if tile_size < 1 or dx_mm <= 0 or dy_mm <= 0:
        raise ValueError("Tile size and cell spacing must be positive.")
    x, y, dx, dy = x_coords_mm, y_coords_mm, dx_mm, dy_mm
    masks = np.zeros((len(layer_geoms), len(y), len(x)), dtype=bool)
    if not masks.size:
        return masks
    layers = [i for i, g in enumerate(layer_geoms) if not g.is_empty]
    parallel = masks.size >= 65536

    # GEOS prepared polygons lazily populate native search structures. Two
    # simultaneous contains_xy calls on the *same* prepared geometry can crash
    # the process on Windows, even after a warm-up query. Use disjoint layer
    # owners when possible; distribute excess cores among tiles of large layers.
    budget = current_performance_budget() if parallel else None
    shards = max(1, budget.cpu_threads // max(1, len(layers))) if budget else 1

    def prepare_layer(i: int):
        geom = layer_geoms[i]
        if geom.area <= 0:
            return []
        r0, r1, c0, c1 = (int(a[0]) for a in grid_windows([geom], x, y, dx, dy))
        if r1 <= r0 or c1 <= c0:
            return []
        rows = (r1 - r0 + tile_size - 1) // tile_size
        cols = (c1 - c0 + tile_size - 1) // tile_size
        tiles = rows * cols
        count = min(shards, tiles)
        # Avoid multi-second GEOS buffer(1e-9) on huge Swiss-cheese pours (>8k vertices);
        # direct prepared contains_xy + boundary-edge intersects_xy matches exactly.
        exact_boundary = int(shapely.get_num_coordinates(geom)) > 8192
        buffered = geom if exact_boundary else geom.buffer(1.0e-9)
        if count > 1 and budget is not None:
            # Leave space for the board, masks and graph. Estimate 128 bytes
            # per vertex for native coordinates, indexes and the WKB snapshot.
            # This is a replication guard, not a bound on GEOS peak allocation.
            available = min(budget.memory_limit_mb, budget.available_ram_mb) * 1024**2
            per_copy = max(1, int(shapely.get_num_coordinates(buffered))) * 128
            count = min(count, max(1, available // (4 * len(layers) * per_copy)))
        # The byte snapshot is exact and shared. Never clip a polygon at a
        # tile seam, or build one duplicate geometry per individual tile.
        source = shapely.to_wkb(buffered) if count > 1 else buffered
        return [
            (i, source, r0, r1, c0, c1, cols, range(j, tiles, count), exact_boundary)
            for j in range(count)
        ]

    def sample(job) -> None:
        i, source, r0, r1, c0, c1, ncols, tiles, exact_boundary = job
        buffered = shapely.from_wkb(source) if isinstance(source, bytes) else source
        prep(buffered)
        for tile in tiles:
            row, col = divmod(tile, ncols)
            r, c = r0 + row * tile_size, c0 + col * tile_size
            rows, cols = slice(r, min(r1, r + tile_size)), slice(c, min(c1, c + tile_size))
            shapely.contains_xy(buffered, x[None, cols], y[rows, None], out=masks[i, rows, cols])
            if exact_boundary:
                sub = masks[i, rows, cols]
                # Catch points lying exactly on the polygon boundary (or within 1e-9 mm).
                rr, cc = np.nonzero(~sub)
                if len(rr):
                    px = x[c + cc]
                    py = y[r + rr]
                    on_b = shapely.intersects_xy(buffered, px, py)
                    if np.any(on_b):
                        sub[rr[on_b], cc[on_b]] = True

    def recover(i: int) -> None:
        parts = shapely.get_parts(layer_geoms[i])
        while np.any(shapely.get_type_id(parts) >= 4):
            parts = shapely.get_parts(parts)
        rasterize_small_parts(small_parts(parts, dx, dy), masks[i], x, y, dx, dy)

    jobs = geometry_map(prepare_layer, layers, parallel=parallel)
    geometry_map(sample, [tile for group in jobs for tile in group], parallel=parallel)
    geometry_map(recover, layers, parallel=parallel)
    return masks


def _events(
    start: np.ndarray, delta: np.ndarray, steps: np.ndarray, first: np.ndarray
) -> np.ndarray:
    """Successive boundary times, including the DDA's accumulated roundoff."""
    count = abs(steps)
    times = np.full((len(steps), int(count.max())), np.inf)
    moving = (steps != 0) & (abs(delta) > 1.0e-12)
    times[moving, :] = abs(1.0 / delta[moving, None])
    boundary = first[moving] + (steps[moving] > 0)
    times[moving, 0] = abs((boundary - start[moving]) / delta[moving])
    np.add.accumulate(times, axis=1, out=times)
    # NaN pads sort after even the (legitimate) infinite boundary times.
    times[np.arange(times.shape[1])[None, :] >= count[:, None]] = np.nan
    return times


def supercover_cells(
    segments: np.ndarray,
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
    *,
    windows: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None = None,
) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Vectorized 4-connected DDA, yielding (segment index, row, column).

    A DDA path is a stable merge of two sorted boundary-time sequences.
    Cumulative addition (not k * dt) and X first on exact ties matter at grid
    corners. The narrow-trace correction uses local, not global, grid origins.
    """
    if not len(segments):
        return
    r0, r1, c0, c1 = (0, len(y), 0, len(x)) if windows is None else windows
    fx = (segments[:, :, 0] - np.asarray(x[c0] - dx * 0.5)[..., None]) / dx
    fy = (segments[:, :, 1] - np.asarray(y[r0] - dy * 0.5)[..., None]) / dy
    cols = np.clip(np.floor(fx).astype(np.intp), 0, np.asarray(c1 - c0 - 1)[..., None])
    rows = np.clip(np.floor(fy).astype(np.intp), 0, np.asarray(r1 - r0 - 1)[..., None])
    dc, dr = cols[:, 1] - cols[:, 0], rows[:, 1] - rows[:, 0]
    c, r = cols[:, 0] + c0, rows[:, 0] + r0
    length = abs(dc) + abs(dr)
    # Axis-aligned traces (including coincident endpoints) need no sorting.
    straight = np.flatnonzero((dc == 0) | (dr == 0))
    ends = np.cumsum(length[straight] + 1, dtype=np.int64)
    if len(ends):
        for start in range(0, ends[-1], _BATCH):
            flat = np.arange(start, min(start + _BATCH, ends[-1]))
            which = np.searchsorted(ends, flat, side="right")
            ids = straight[which]
            k = flat - ends[which] + length[ids] + 1
            yield ids, r[ids] + np.sign(dr[ids]) * k, c[ids] + np.sign(dc[ids]) * k

    diagonal = np.flatnonzero((dc != 0) & (dr != 0))
    diagonal = diagonal[np.argsort(-length[diagonal])]
    start = 0
    while start < len(diagonal):
        # Bound temporary matrices even with one board-length diagonal and
        # thousands of short tracks. No Python loop over traces or pixels.
        longest = int(length[diagonal[start]])
        ids = diagonal[start : start + max(1, _BATCH // longest)]
        start += len(ids)
        tx = _events(fx[ids, 0], fx[ids, 1] - fx[ids, 0], dc[ids], cols[ids, 0])
        ty = _events(fy[ids, 0], fy[ids, 1] - fy[ids, 0], dr[ids], rows[ids, 0])
        order = np.argsort(np.column_stack((tx, ty)), axis=1, kind="stable")[:, :longest]
        x_steps = np.cumsum(order < tx.shape[1], axis=1)
        iz, k = np.nonzero(np.arange(longest + 1)[None, :] <= length[ids, None])
        x_count = np.where(k == 0, 0, x_steps[iz, k - 1])
        ix = ids[iz]
        yield ix, r[ix] + np.sign(dr[ix]) * (k - x_count), c[ix] + np.sign(dc[ix]) * x_count


def rasterize_traces_supercover_batch(
    traces: Sequence[Any] | np.ndarray,
    mask: np.ndarray,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    *,
    antipads: LayerSpatialIndex | None = None,
    antipad_mask: np.ndarray | None = None,
) -> np.ndarray:
    """OR traces into mask. Numeric (N,2,2) endpoints bypass object unpacking."""
    if not len(traces):
        return mask
    if isinstance(traces, np.ndarray) and traces.ndim == 3:
        segments = np.asarray(traces, dtype=np.float64)
        polylines = 0
    else:
        raw = [
            (item.start_mm, item.end_mm) if isinstance(item, TraceSegment) else item[:2]
            for item in traces
            if isinstance(item, TraceSegment) or (isinstance(item, tuple) and len(item) == 3)
        ]
        simple = len(raw)
        for item in traces:
            if isinstance(item, LineString):
                coords = list(item.coords)
                raw.extend(zip(coords[:-1], coords[1:], strict=True))
        polylines = len(raw) - simple
        segments = np.asarray(raw, dtype=np.float64)
    if not len(segments):
        return mask
    clipped = None
    if antipads is not None:
        if antipad_mask is None:
            raise ValueError("A rasterized antipad mask is required.")
        clipped = antipads.intersects(shapely.linestrings(segments))
        if polylines:
            clipped[-polylines:] = True
    for ids, r, c in supercover_cells(segments, x_coords_mm, y_coords_mm, dx_mm, dy_mm):
        if clipped is not None:
            # A trace geometrically clear of every void must not be broken
            # merely because its supercover shares a coarse antipad cell.
            keep = ~(clipped[ids] & antipad_mask[r, c])
            r, c = r[keep], c[keep]
        mask[r, c] = True
    return mask


@dataclass(frozen=True, slots=True, eq=False)
class CopperOwnership:
    """Single-owner raster plus sparse overflow for shared coarse cells.

    Net zero means no copper. At overlay time suppress every solved raw net,
    not every cell it touches: another unsolved conductor may share that cell.
    """

    primary: np.ndarray
    extra_cells: np.ndarray
    extra_nets: np.ndarray

    def project(self, included: np.ndarray, out: np.ndarray) -> None:
        # Codes are known-valid by construction; avoid take's mode="raise"
        # copy of the complete layer.
        np.take(included, self.primary, out=out, mode="clip")
        if len(self.extra_cells):
            out.ravel()[self.extra_cells[included[self.extra_nets] > 0]] = 1.0


def rasterize_ownership(
    polygons: Sequence[tuple[int, BaseGeometry]],
    traces: Sequence[tuple[int, TraceSegment]],
    pads: Sequence[tuple[int, Pad]],
    x: np.ndarray,
    y: np.ndarray,
    dx: float,
    dy: float,
) -> CopperOwnership:
    """Thermal center-sample, supercover and inclusive-pad rules in one pass.

    Testing buffered polygon membership by local window gives the OR of all
    contributing nets without merging unrelated pours or storing N dense masks.
    """
    ny, nx = len(y), len(x)
    primary = np.zeros((ny, nx), dtype=np.int32)
    duplicates = []

    def stamp(r: np.ndarray, c: np.ndarray, owner: np.ndarray) -> None:
        previous = primary[r, c]
        primary[r, c] = owner
        # Keep both displaced owners from prior batches and simultaneous hits
        # in this batch, independent of NumPy's repeated-index write ordering.
        saved = (previous != 0) & (previous != owner)
        conflict = owner != primary[r, c]
        for select, codes in ((saved, previous), (conflict, owner)):
            if np.any(select):
                flat = r[select] * nx + c[select]
                duplicates.append(flat + (ny * nx) * codes[select].astype(np.int64))

    if polygons:
        labels, shapes = (np.asarray(a) for a in zip(*polygons, strict=True))
        n_coords = shapely.get_num_coordinates(shapes)
        large = n_coords > 8192
        buffered = np.empty(len(shapes), dtype=object)
        large_idx = np.flatnonzero(large)
        if len(large_idx):
            # Private WKB clone so concurrent layer workers never share GEOS ptr_prepared.
            buffered[large_idx] = shapely.from_wkb(shapely.to_wkb(shapes[large_idx]))
        small_idx = np.flatnonzero(~large)
        if len(small_idx):
            buffered[small_idx] = shapely.buffer(shapes[small_idx], 1.0e-9, quad_segs=16)
        shapely.prepare(buffered)
        for ids, r, c in window_cells(*grid_windows(shapes, x, y, dx, dy)):
            px, py = x[c], y[r]
            inside = shapely.contains_xy(buffered[ids], px, py)
            if np.any(large):
                rem = np.flatnonzero((~inside) & large[ids])
                if len(rem):
                    on_b = shapely.intersects_xy(buffered[ids[rem]], px[rem], py[rem])
                    if np.any(on_b):
                        inside[rem[on_b]] = True
            stamp(r[inside], c[inside], labels[ids[inside]])
    if traces:
        labels = np.asarray([net for net, _ in traces], dtype=np.int32)
        ends = np.asarray([(t.start_mm, t.end_mm) for _, t in traces], dtype=float)
        for ids, r, c in supercover_cells(ends, x, y, dx, dy):
            stamp(r, c, labels[ids])
    if pads:
        labels = np.asarray([net for net, _ in pads], dtype=np.int32)
        px, py, w, h = np.asarray(
            [(p.x_mm, p.y_mm, p.width_mm, p.height_mm) for _, p in pads], dtype=float
        ).T
        hw, hh = np.maximum(0, w) / 2, np.maximum(0, h) / 2
        x0, y0 = x[0] - dx / 2, y[0] - dy / 2
        c0 = np.clip(np.floor((px - hw - x0) / dx).astype(np.intp), 0, nx - 1)
        c1 = np.clip(np.floor((px + hw - x0) / dx).astype(np.intp), 0, nx - 1)
        r0 = np.clip(np.floor((py - hh - y0) / dy).astype(np.intp), 0, ny - 1)
        r1 = np.clip(np.floor((py + hh - y0) / dy).astype(np.intp), 0, ny - 1)
        for ids, r, c in window_cells(r0, r1 + 1, c0, c1 + 1):
            stamp(r, c, labels[ids])

    keys = np.unique(np.concatenate(duplicates)) if duplicates else np.empty(0, dtype=np.int64)
    extra_nets, extra_cells = np.divmod(keys, ny * nx)
    for a in (primary, extra_cells, extra_nets):
        a.setflags(write=False)
    return CopperOwnership(primary, extra_cells, extra_nets)


def polygon_cell_areas(
    copper: BaseGeometry,
    x0: float,
    y0: float,
    dx: float,
    dy: float,
    ny: int,
    nx: int,
    *,
    perimeter_mm: np.ndarray | None = None,
) -> np.ndarray:
    """Integrate polygon coverage in grid units using Green's theorem.

    Each directed edge contributes -integral(y dx) for a CCW exterior. Split at
    grid lines so the integral is a trapezoid in one cell plus a constant strip
    in every row below it. One reverse prefix sum accumulates those strips.
    This avoids a GEOS intersection per cell and preserves sub-pitch features.
    """
    area = np.zeros((ny, nx), dtype=np.float64)
    if copper.is_empty or not nx or not ny:
        return area
    rings, parents = shapely.get_rings(shapely.get_parts(copper), return_index=True)
    if not len(rings):
        return area
    exterior = np.r_[True, parents[1:] != parents[:-1]]
    sign = np.where(shapely.is_ccw(rings) == exterior, 1.0, -1.0)
    points, ids = shapely.get_coordinates(rings, return_index=True)
    points[:, 0] = (points[:, 0] - x0) / dx
    points[:, 1] = (points[:, 1] - y0) / dy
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
