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
from concurrent.futures import Future, wait
from dataclasses import fields
from typing import Any

import numpy as np
import shapely
from shapely.geometry.base import BaseGeometry

from .mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    build_board_layer_specs,
)
from .mesh_geometry import board_extent_mm
from .progressive_hooks import check_solver_cancelled
from .raster_ops import geometry_stage


def _await_build(future: Future):
    """Allow a waiter to leave without cancelling another solve's shared build."""
    while not future.done():
        check_solver_cancelled()
        wait((future,), timeout=0.05)
    check_solver_cancelled()
    return future.result()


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
        x0, y0, x1, y1 = board_extent_mm(board)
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
        self._auto_cut_cells: dict[tuple[str, float], bool] = {}
        self._ownership_lock = threading.Lock()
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
        # BoardDiscretization already serializes builders of the same net.
        # Never hold the native graph lock during expensive preview geometry.
        mesh = super().copper(net)
        with self._cache_lock:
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
            return _await_build(job)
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
            return _await_build(job)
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
        with self._ownership_lock:
            hit_base = self._base_fills.get(key)
            if hit_base is not None:
                self._base_fills.move_to_end(key)
                return hit_base
            b_job = self._base_fills_pending.get(key)
            b_first = b_job is None
            if b_first:
                b_job = self._base_fills_pending[key] = Future()
        if not b_first and b_job is not None:
            return _await_build(b_job)
        try:
            from .mesh_geometry import rasterize_board_copper_fill as _fast_copper_fill
            from .thermal_board_extract import resolve_copper_fill_rasterizer

            copper_fill_fn = resolve_copper_fill_rasterizer()
            size = len(layer_names) * len(x_coords_mm) * len(y_coords_mm)
            with geometry_stage("solver.copper_ownership", size):
                if copper_fill_fn is _fast_copper_fill:
                    base_arr = _fast_copper_fill(
                        self._snapshot,
                        layer_names,
                        x_coords_mm,
                        y_coords_mm,
                        dx_mm,
                        dy_mm,
                        None,
                        _poly_cache=self._geometry_index().polygon,
                    )
                else:
                    base_arr = copper_fill_fn(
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

    def power_grid(
        self,
        net: str,
        coupled: bool,
        dx_mm: float | None = None,
        max_grid_cells: int | None = None,
        force_cut_cells: bool = False,
    ) -> BoardDiscretization:
        eff_pitch = float(self.requested_dx_mm if dx_mm is None else dx_mm)
        if not math.isfinite(eff_pitch) or eff_pitch <= 0:
            raise ValueError("Grid spacing must be positive and finite.")
        base_max_cells = self.max_grid_cells if max_grid_cells is None else int(max_grid_cells)
        deep_stack = len(self._layer_names) >= 6
        eff_max_cells = (
            min(base_max_cells, 500_000)
            if (coupled and deep_stack)
            else base_max_cells
        )
        prefetched: tuple[list, list] | None = None
        if force_cut_cells:
            use_cut = True
        elif coupled and deep_stack:
            use_cut = False
        elif deep_stack:
            auto_key = (net, eff_pitch)
            with self._graph_lock:
                cached_cut = self._auto_cut_cells.get(auto_key)
            if cached_cut is not None:
                use_cut = cached_cut
            else:
                layers, vias = build_board_layer_specs(
                    self._snapshot, net, _index=self._geometry_index()
                )
                prefetched = (layers, vias)
                # A small rail can contain hundreds of antipads from unrelated vias.
                # Bound clipping by this net's geometry and sampled perimeter, not
                # stack depth alone. Keep the cheap path for board-wide planes.
                polygons = [
                    g for spec in layers for g in spec.polygons
                    if isinstance(g, BaseGeometry) and not g.is_empty
                ]
                parts = shapely.get_parts(polygons)
                holes = int(shapely.get_num_interior_rings(parts).sum())
                primitives = sum(len(s.polygons) + len(s.traces) for s in layers)
                use_cut = bool(
                    holes < 32
                    or (
                        primitives <= 2048
                        and shapely.get_num_coordinates(parts).sum() <= 100_000
                        and shapely.length(parts).sum() / eff_pitch <= 16_000
                    )
                )
                with self._graph_lock:
                    self._auto_cut_cells[auto_key] = use_cut
        else:
            use_cut = True

        def build():
            board = self._snapshot
            bounds = board.bounding_box_mm() if coupled else None
            if bounds is not None and not (board.outline and board.outline.exterior_mm):
                x0, y0, x1, y1 = bounds
                bounds = (x0 - eff_pitch, y0 - eff_pitch, x1 + eff_pitch, y1 + eff_pitch)
            if prefetched is not None:
                layers, vias = prefetched
            else:
                layers, vias = build_board_layer_specs(board, net, _index=self._geometry_index())
            return CopperMesh.from_specs(
                layers,
                vias,
                dx_mm=eff_pitch,
                dy_mm=eff_pitch,
                bounds_mm=bounds,
                use_cut_cells=use_cut,
                auto_coarsen=True,
                max_grid_cells=eff_max_cells,
            )

        mode = "thermal" if coupled else "dc"
        mesh = self.native_mesh((mode, net, eff_pitch, use_cut, eff_max_cells), build)
        return _PowerGrid(self, net, mesh, max_grid_cells=base_max_cells)


class _PowerGrid(BoardDiscretization):
    """A single-net view at the exact origin and spacing of the native solve."""

    def __init__(
        self,
        owner: CachedDiscretization,
        net: str,
        mesh: CopperMesh,
        *,
        max_grid_cells: int | None = None,
    ):
        self._owner = owner
        self._snapshot = owner._snapshot
        self.max_grid_cells = owner.max_grid_cells if max_grid_cells is None else max_grid_cells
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
