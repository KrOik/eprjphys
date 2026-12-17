"""Board-local mesh reuse without changing the solver's physical lattice.

A fixed-grid preview has a padded, board-wide raster; production DC trims to
copper, thermal uses the board boundary, and the AC solver carves milled slots.
Never interchange these graphs, even if their nominal pitch is identical.
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import fields
from typing import Any

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from eprjphys.core.ir import CopperPolygon

from .mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    _board_extent_mm,
    build_board_layer_specs,
)
from .raster_ops import (
    CopperOwnership,
    geometry_map,
    geometry_stage,
    grid_windows,
    rasterize_ownership,
    window_cells,
)


class CachedDiscretization(BoardDiscretization):
    """One immutable snapshot and a bounded, single-flight native mesh LRU.

    Only immutable copper is cached. Source/sink masks, LU objects, temperatures
    and excitation-specific results remain private to the request. The actual
    mesh build runs outside the lock, so scans of different rails can overlap.
    """

    def __init__(self, board, dx_mm, max_grid_cells):
        self.requested_dx_mm = dx_mm
        # The common preview lattice may not fit even when a single net fits.
        # Keep its metadata bounded; native solvers still coarsen independently
        # from the *requested* spacing using their original extent and limits.
        if not math.isfinite(dx_mm) or dx_mm <= 0:
            raise ValueError("Grid spacing must be positive and finite.")
        x0, y0, x1, y1 = _board_extent_mm(board)
        layers = len(board.copper_layers())
        if not layers or max_grid_cells < layers * 9:
            raise ValueError("Insufficient grid budget for the copper stack.")
        while True:
            nx = math.ceil((x1 - x0) / dx_mm + 2 - 1e-9)
            ny = math.ceil((y1 - y0) / dx_mm + 2 - 1e-9)
            cells = nx * ny * layers
            if cells <= max_grid_cells:
                break
            dx_mm *= 1.02 * math.sqrt(cells / max_grid_cells)
        super().__init__(board, dx_mm, max_grid_cells)
        self._graph_lock = threading.Lock()
        self._ready = OrderedDict()
        self._pending = {}
        self._ownership_lock = threading.Lock()
        self._ownership_grids: OrderedDict[
            tuple, tuple[dict[str, int], list[CopperOwnership], list[np.ndarray | None]]
        ] = OrderedDict()
        self._ownership_pending: dict[tuple, Future] = {}
        self._base_fills: OrderedDict[tuple, np.ndarray] = OrderedDict()
        self._base_fills_pending: dict[tuple, Future] = {}
        self._thermal_lock = threading.Lock()
        self._thermal_models: OrderedDict[tuple, tuple[Any, threading.Lock]] = OrderedDict()
        self._thermal_pending: dict[tuple, Future] = {}
        self.graph_hits = self.graph_builds = 0

    def copper(self, net):
        # Preserve the fixed-lattice preview's strict no-coarsening contract.
        if self.dx_mm != self.requested_dx_mm:
            raise ValueError("Board lattice exceeds max_grid_cells.")
        with self._graph_lock:
            mesh = super().copper(net)
            # Studies keep their own live references; bound the preview cache too.
            if len(self._nets) > 6:
                self._nets.pop(next(iter(self._nets)))
            return mesh

    def native_mesh(self, key: tuple, build: Callable[[], CopperMesh]) -> CopperMesh:
        with self._graph_lock:
            hit = self._ready.get(key)
            if hit is not None:
                self._ready.move_to_end(key)
                self.graph_hits += 1
                return hit[0]
            job = self._pending.get(key)
            first = job is None
            if first:
                job = self._pending[key] = Future()
            else:
                self.graph_hits += 1
        if not first:
            return job.result()
        try:
            mesh = build()
            # Limit both count and visible array storage. Keep at most one
            # oversize graph; in-flight readers hold ordinary strong references.
            size = sum(
                value.nbytes
                for f in fields(mesh)
                if isinstance(value := getattr(mesh, f.name), np.ndarray)
            )
            with self._graph_lock:
                self.graph_builds += 1
                self._ready[key] = mesh, size
                while len(self._ready) > 1 and (
                    len(self._ready) > 8 or sum(v[1] for v in self._ready.values()) > 96 * 1024**2
                ):
                    self._ready.popitem(last=False)
            job.set_result(mesh)
            return mesh
        except BaseException as exc:
            job.set_exception(exc)
            raise
        finally:
            with self._graph_lock:
                self._pending.pop(key, None)

    def get_or_build_thermal_model(
        self, key: tuple, build: Callable[[], Any]
    ) -> tuple[Any, threading.Lock]:
        """Thread-safe bounded LRU for board-wide CachedThermalModel + SPD preconditioner reuse."""
        with self._thermal_lock:
            hit = self._thermal_models.get(key)
            if hit is not None:
                self._thermal_models.move_to_end(key)
                return hit
            job = self._thermal_pending.get(key)
            first = job is None
            if first:
                job = self._thermal_pending[key] = Future()
        if not first and job is not None:
            return job.result()
        try:
            built = (build(), threading.Lock())
            with self._thermal_lock:
                self._thermal_models[key] = built
                while len(self._thermal_models) > 2:
                    self._thermal_models.popitem(last=False)
            if job is not None:
                job.set_result(built)
            return built
        except BaseException as exc:
            if job is not None:
                job.set_exception(exc)
            raise
        finally:
            with self._thermal_lock:
                self._thermal_pending.pop(key, None)

    def _build_ownership_for_lattice(
        self,
        layer_names: tuple[str, ...],
        x_coords_mm: np.ndarray,
        y_coords_mm: np.ndarray,
        dx_mm: float,
        dy_mm: float,
    ) -> tuple[dict[str, int], list[CopperOwnership]]:
        index = self._geometry_index()
        positions = {name: i for i, name in enumerate(layer_names)}
        codes: dict[str, int] = {}
        raw_polys: list[list[tuple[int, CopperPolygon]]] = [[] for _ in positions]
        traces: list[list] = [[] for _ in positions]
        rects: list[list] = [[] for _ in positions]

        def add_raw_poly(net: str, p: CopperPolygon) -> None:
            if p.layer in positions and len(p.exterior_mm) >= 3:
                raw_polys[positions[p.layer]].append((codes.setdefault(net, len(codes) + 1), p))

        for (net, _layer), group in index.pours.items():
            for p in group:
                add_raw_poly(net, p)
        for (net, layer), tracks in index.traces.items():
            if layer in positions:
                code = codes.setdefault(net, len(codes) + 1)
                traces[positions[layer]].extend((code, tr) for tr in tracks)
        for net, pads in index.pads.items():
            for pad in pads:
                if pad.copper_polygons:
                    for p in pad.copper_polygons:
                        add_raw_poly(net, p)
                elif pad.layer in positions:
                    rects[positions[pad.layer]].append((codes.setdefault(net, len(codes) + 1), pad))

        ny_l, nx_l = len(y_coords_mm), len(x_coords_mm)

        def build(i: int) -> CopperOwnership:
            simple_p: list[tuple[int, Any]] = []
            perforated: list[tuple[int, Any]] = []
            hole_free: list[tuple[int, CopperPolygon]] = []
            for code_p, cp in raw_polys[i]:
                if not cp.holes_mm:
                    hole_free.append((code_p, cp))
                else:
                    geom_p = index.polygon(cp)
                    if not geom_p.is_empty:
                        for part in shapely.get_parts(geom_p):
                            if shapely.get_num_interior_rings(part) >= 16:
                                perforated.append((code_p, part))
                            else:
                                simple_p.append((code_p, part))

            if hole_free:
                p_x0: list[float] = []
                p_x1: list[float] = []
                p_y0: list[float] = []
                p_y1: list[float] = []
                hf_codes: list[int] = []
                hf_arrs: list[np.ndarray] = []
                for code_p, cp in hole_free:
                    arr = np.asarray(cp.exterior_mm, dtype=np.float64)
                    p_x0.append(float(arr[:, 0].min()))
                    p_x1.append(float(arr[:, 0].max()))
                    p_y0.append(float(arr[:, 1].min()))
                    p_y1.append(float(arr[:, 1].max()))
                    hf_codes.append(code_p)
                    hf_arrs.append(arr)
                c_lo = np.searchsorted(x_coords_mm, np.asarray(p_x0) - 1.0e-9, side="left")
                c_hi = np.searchsorted(x_coords_mm, np.asarray(p_x1) + 1.0e-9, side="right")
                r_lo = np.searchsorted(y_coords_mm, np.asarray(p_y0) - 1.0e-9, side="left")
                r_hi = np.searchsorted(y_coords_mm, np.asarray(p_y1) + 1.0e-9, side="right")
                hit_ids = np.flatnonzero((c_lo < c_hi) & (r_lo < r_hi))

                coord_chunks: list[np.ndarray] = []
                idx_chunks: list[np.ndarray] = []
                kept_codes: list[int] = []
                out_k = 0
                for idx_h in hit_ids.tolist():
                    arr = hf_arrs[idx_h]
                    if arr[0, 0] != arr[-1, 0] or arr[0, 1] != arr[-1, 1]:
                        arr = np.vstack((arr, arr[0:1]))
                    if len(arr) < 4:
                        continue
                    coord_chunks.append(arr)
                    idx_chunks.append(np.full(len(arr), out_k, dtype=np.intp))
                    kept_codes.append(hf_codes[idx_h])
                    out_k += 1
                if coord_chunks:
                    rings = shapely.linearrings(
                        np.vstack(coord_chunks), indices=np.concatenate(idx_chunks)
                    )
                    polys_arr = shapely.polygons(rings)
                    valid = shapely.is_valid(polys_arr)
                    if not np.all(valid):
                        polys_arr = polys_arr.copy()
                        polys_arr[~valid] = shapely.make_valid(polys_arr[~valid])
                    parts, parent_idx = shapely.get_parts(polys_arr, return_index=True)
                    ok_part = (shapely.get_type_id(parts) == 3) & (~shapely.is_empty(parts))
                    if np.any(ok_part):
                        for p_geom, p_par in zip(
                            parts[ok_part].tolist(), parent_idx[ok_part].tolist(), strict=False
                        ):
                            simple_p.append((kept_codes[p_par], p_geom))

            fast_batch = len(simple_p) > 256
            owned = rasterize_ownership(
                () if fast_batch else simple_p,
                traces[i],
                rects[i],
                x_coords_mm,
                y_coords_mm,
                dx_mm,
                dy_mm,
            )
            if not perforated and not fast_batch:
                return owned

            primary = owned.primary.copy()
            dups = []
            if len(owned.extra_cells):
                dups.append(
                    owned.extra_cells.astype(np.int64)
                    + (ny_l * nx_l) * owned.extra_nets.astype(np.int64)
                )

            def stamp(r_s: np.ndarray, c_s: np.ndarray, owner_s: np.ndarray) -> None:
                if not len(r_s):
                    return
                prev = primary[r_s, c_s]
                primary[r_s, c_s] = owner_s
                saved = (prev != 0) & (prev != owner_s)
                conflict = owner_s != primary[r_s, c_s]
                for sel, cds in ((saved, prev), (conflict, owner_s)):
                    if np.any(sel):
                        flat = r_s[sel] * nx_l + c_s[sel]
                        dups.append(flat + (ny_l * nx_l) * cds[sel].astype(np.int64))

            if fast_batch:
                labels_b = np.asarray([c_val for c_val, _ in simple_p], dtype=np.int32)
                shapes_b = np.asarray([g_val for _, g_val in simple_p], dtype=object)
                buf_b = shapely.buffer(shapes_b, 1.0e-9, quad_segs=2)
                shapely.prepare(buf_b)
                for p_ids, r_b, c_b in window_cells(
                    *grid_windows(shapes_b, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
                ):
                    in_b = shapely.contains_xy(buf_b[p_ids], x_coords_mm[c_b], y_coords_mm[r_b])
                    stamp(r_b[in_b], c_b[in_b], labels_b[p_ids[in_b]])

            for code_p, part in perforated:
                n_holes = shapely.get_num_interior_rings(part)
                ext_poly = shapely.polygons(shapely.get_exterior_ring(part))
                ext_buf = shapely.buffer(ext_poly, 1.0e-9, quad_segs=16)
                shapely.prepare(ext_buf)
                pm = np.zeros((ny_l, nx_l), dtype=bool)
                for _, r_e, c_e in window_cells(
                    *grid_windows([ext_poly], x_coords_mm, y_coords_mm, dx_mm, dy_mm)
                ):
                    hit_e = shapely.contains_xy(ext_buf, x_coords_mm[c_e], y_coords_mm[r_e])
                    pm[r_e[hit_e], c_e[hit_e]] = True
                hole_rings = [shapely.get_interior_ring(part, h_i) for h_i in range(n_holes)]
                hole_polys = shapely.polygons(hole_rings)
                hole_buf = shapely.buffer(hole_polys, -1.0e-9, quad_segs=4)
                shapely.prepare(hole_buf)
                for h_ids, r_h, c_h in window_cells(
                    *grid_windows(hole_polys, x_coords_mm, y_coords_mm, dx_mm, dy_mm)
                ):
                    in_h = shapely.contains_xy(
                        hole_buf[h_ids], x_coords_mm[c_h], y_coords_mm[r_h]
                    )
                    pm[r_h[in_h], c_h[in_h]] = False
                r_hit, c_hit = np.nonzero(pm)
                if len(r_hit):
                    stamp(r_hit, c_hit, np.full(len(r_hit), code_p, dtype=np.int32))
            keys = np.unique(np.concatenate(dups)) if dups else np.empty(0, dtype=np.int64)
            extra_nets, extra_cells = np.divmod(keys, ny_l * nx_l)
            for arr in (primary, extra_cells, extra_nets):
                arr.setflags(write=False)
            return CopperOwnership(primary, extra_cells, extra_nets)

        parallel = (
            len(self._snapshot.traces) + len(self._snapshot.pads) >= 128
            or len(positions) * len(x_coords_mm) * len(y_coords_mm) >= 65536
        )
        return codes, geometry_map(build, range(len(positions)), parallel=parallel)

    def _board_copper_fill_for_lattice(
        self,
        layer_names: tuple[str, ...],
        x_coords_mm: np.ndarray,
        y_coords_mm: np.ndarray,
        dx_mm: float,
        dy_mm: float,
        solved_copper: Mapping[str, Any] | None = None,
    ) -> np.ndarray:
        solved = solved_copper or {}
        for result in solved.values():
            if (
                result.layer_names != layer_names
                or result.dx_mm != dx_mm
                or result.dy_mm != dy_mm
                or not np.array_equal(result.x_coords_mm, x_coords_mm)
                or not np.array_equal(result.y_coords_mm, y_coords_mm)
            ):
                raise ValueError("Thermal and electrical lattices must coincide.")

        key = (
            tuple(layer_names),
            float(dx_mm),
            float(dy_mm),
            float(x_coords_mm[0]) if len(x_coords_mm) else 0.0,
            float(y_coords_mm[0]) if len(y_coords_mm) else 0.0,
            len(x_coords_mm),
            len(y_coords_mm),
        )
        if not solved:
            with self._ownership_lock:
                hit_base = self._base_fills.get(key)
                if hit_base is not None:
                    self._base_fills.move_to_end(key)
                    return hit_base
                entry_existing = self._ownership_grids.get(key)
                if entry_existing is not None:
                    _, ex_layers, ex_slot = entry_existing
                    if ex_slot[0] is None:
                        base = np.empty(
                            (len(ex_layers), len(y_coords_mm), len(x_coords_mm)), dtype=np.float64
                        )
                        for i, layer in enumerate(ex_layers):
                            np.not_equal(layer.primary, 0, out=base[i])
                        base.setflags(write=False)
                        ex_slot[0] = base
                    self._base_fills[key] = ex_slot[0]
                    return ex_slot[0]
                b_job = self._base_fills_pending.get(key)
                b_first = b_job is None
                if b_first:
                    b_job = self._base_fills_pending[key] = Future()
            if not b_first and b_job is not None:
                return b_job.result()
            try:
                from .thermal_25d import _rasterize_board_copper_fill

                size = len(layer_names) * len(x_coords_mm) * len(y_coords_mm)
                with geometry_stage("solver.copper_ownership", size):
                    base_arr = _rasterize_board_copper_fill(
                        self._snapshot,
                        layer_names,
                        x_coords_mm,
                        y_coords_mm,
                        dx_mm,
                        dy_mm,
                        None,
                    )
                base_arr.setflags(write=False)
                with self._ownership_lock:
                    self._base_fills[key] = base_arr
                    while len(self._base_fills) > 4:
                        self._base_fills.popitem(last=False)
                if b_job is not None:
                    b_job.set_result(base_arr)
                return base_arr
            except BaseException as exc:
                if b_job is not None:
                    b_job.set_exception(exc)
                raise
            finally:
                with self._ownership_lock:
                    self._base_fills_pending.pop(key, None)

        with self._ownership_lock:
            entry = self._ownership_grids.get(key)
            if entry is not None:
                self._ownership_grids.move_to_end(key)
                job = None
                first = False
            else:
                job = self._ownership_pending.get(key)
                first = job is None
                if first:
                    job = self._ownership_pending[key] = Future()

        if entry is None:
            if not first and job is not None:
                codes, layers, base_slot = job.result()
            else:
                try:
                    size = len(layer_names) * len(x_coords_mm) * len(y_coords_mm)
                    with geometry_stage("solver.copper_ownership", size):
                        codes, layers = self._build_ownership_for_lattice(
                            layer_names, x_coords_mm, y_coords_mm, dx_mm, dy_mm
                        )
                    base_slot: list[np.ndarray | None] = [None]
                    built = (codes, layers, base_slot)
                    with self._ownership_lock:
                        self._ownership_grids[key] = built
                        while len(self._ownership_grids) > 4:
                            self._ownership_grids.popitem(last=False)
                    if job is not None:
                        job.set_result(built)
                    codes, layers, base_slot = built
                except BaseException as exc:
                    if job is not None:
                        job.set_exception(exc)
                    raise
                finally:
                    with self._ownership_lock:
                        self._ownership_pending.pop(key, None)
        else:
            codes, layers, base_slot = entry

        if not solved:
            with self._ownership_lock:
                if base_slot[0] is None:
                    base = np.empty(
                        (len(layers), len(y_coords_mm), len(x_coords_mm)), dtype=np.float64
                    )
                    for i, layer in enumerate(layers):
                        np.not_equal(layer.primary, 0, out=base[i])
                    base.setflags(write=False)
                    base_slot[0] = base
                return base_slot[0]

        included = np.ones(len(codes) + 1, dtype=np.float64)
        included[0] = 0.0
        for net in solved:
            included[codes.get(net, 0)] = 0.0
        fill = np.empty((len(layers), len(y_coords_mm), len(x_coords_mm)), dtype=np.float64)
        for i, layer in enumerate(layers):
            layer.project(included, fill[i])
        for result in solved.values():
            fraction = result.conductance_scale
            if fraction is None:
                np.maximum(fill, result.copper_mask, out=fill)
            else:
                np.maximum(fill, fraction, out=fill, where=result.copper_mask)
        np.minimum(fill, 1.0, out=fill)
        fill.setflags(write=False)
        return fill

    def power_grid(self, net: str, coupled: bool) -> BoardDiscretization:
        def build():
            pitch = self.requested_dx_mm
            board = self._snapshot
            bounds = board.bounding_box_mm() if coupled else None
            if bounds is not None and not (board.outline and board.outline.exterior_mm):
                x0, y0, x1, y1 = bounds
                bounds = (x0 - pitch, y0 - pitch, x1 + pitch, y1 + pitch)
            layers, vias = build_board_layer_specs(board, net, _index=self._geometry_index())
            deep_stack = len(layers) >= 6
            eff_max_cells = (
                min(self.max_grid_cells, 500_000)
                if (coupled and deep_stack)
                else self.max_grid_cells
            )
            if coupled and deep_stack:
                use_cut = False
            elif deep_stack:
                hole_cnt = sum(
                    shapely.get_num_interior_rings(part)
                    for spec in layers
                    for g in spec.polygons
                    if isinstance(g, BaseGeometry) and not g.is_empty
                    for part in shapely.get_parts(g)
                )
                use_cut = hole_cnt < 32
            else:
                use_cut = True
            return CopperMesh.from_specs(
                layers,
                vias,
                dx_mm=pitch,
                dy_mm=pitch,
                bounds_mm=bounds,
                use_cut_cells=use_cut,
                auto_coarsen=True,
                max_grid_cells=eff_max_cells,
            )

        mesh = self.native_mesh(("thermal" if coupled else "dc", net), build)
        return _PowerGrid(self, net, mesh)


class _PowerGrid(BoardDiscretization):
    """A single-net view at the exact origin and spacing of the native solve."""

    def __init__(self, owner: CachedDiscretization, net: str, mesh: CopperMesh):
        self._owner = owner
        self._snapshot = owner._snapshot
        self.max_grid_cells = owner.max_grid_cells
        self.dx_mm = mesh.dx_mm
        self.x_coords_mm, self.y_coords_mm = mesh.x_coords_mm, mesh.y_coords_mm
        self.use_cut_cells = mesh.dc_u is not None
        self._nets = {net: mesh}
        self.bounds_mm = (
            self.x_coords_mm[0] - 0.5 * mesh.dx_mm,
            self.y_coords_mm[0] - 0.5 * mesh.dy_mm,
            self.x_coords_mm[-1] + 0.5 * mesh.dx_mm,
            self.y_coords_mm[-1] + 0.5 * mesh.dy_mm,
        )

    def copper(self, net):
        return self._nets[net]

    def get_or_build_thermal_model(
        self, key: tuple, build: Callable[[], Any]
    ) -> tuple[Any, threading.Lock]:
        return self._owner.get_or_build_thermal_model(key, build)

    def board_copper_fill(self, solved_copper=None):
        # Reuse the owner's board-wide copper ownership across all rails on the same lattice.
        mesh = next(iter(self._nets.values()))
        return self._owner._board_copper_fill_for_lattice(
            mesh.layer_names,
            self.x_coords_mm,
            self.y_coords_mm,
            mesh.dx_mm,
            mesh.dy_mm,
            solved_copper,
        )
