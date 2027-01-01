"""Process-local, byte-bounded thermal operators and warm starts."""

from __future__ import annotations

import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, fields

import numpy as np
import psutil
from scipy.ndimage import map_coordinates
from scipy.sparse import issparse

from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_25d import CachedThermalModel, Thermal25DResult
from eprjphys.solvers.thermal_linear import MIB


@dataclass
class ThermalState:
    model: CachedThermalModel
    result: Thermal25DResult | None = None
    joule_power_w: float = 0.0
    supply_joule_power_w: float = 0.0
    ground_joule_power_w: float = 0.0
    drop_mv: float | None = None
    joule_rails_summary: tuple[dict, ...] = ()
    iterations: int = 0
    feedback_ok: bool = True

    def retained_bytes(self):
        # Count backing buffers, including views. SuperLU exposes nnz without
        # materializing copies of L and U. Reserve index and allocator overhead.
        model = self.model
        seen = set()

        def size(value):
            if isinstance(value, np.ndarray):
                while isinstance(value.base, np.ndarray):
                    value = value.base
                if id(value) in seen:
                    return 0
                seen.add(id(value))
                return value.nbytes
            if issparse(value):
                return size(value.data) + size(value.indices) + size(value.indptr)
            return 0

        used = sum(map(size, vars(model).values()))
        for spec in (*model.junction_specs, *model.surface_specs, self.result):
            if spec is not None:
                used += sum(size(getattr(spec, f.name)) for f in fields(spec))
        if model._lu_factor is not None:
            used += 18 * model._lu_factor.nnz + 128 * model.n_total
        if model._amg_hierarchy is not None:
            for level in model._amg_hierarchy.levels:
                used += sum(map(size, vars(level).values()))
        return used + MIB


class ThermalCache:
    """A leased operator has a single owner, including its mutable solver workspace."""

    def __init__(self, capacity=6, max_bytes=512 * MIB):
        self.capacity = capacity
        self.max_bytes = max_bytes
        self._idle = OrderedDict()
        self._busy = set()
        self._changed = threading.Condition()
        self._generation = 0
        self.bytes = 0

    def clear(self):
        with self._changed:
            self._generation += 1
            self._idle.clear()
            self.bytes = 0

    @contextmanager
    def lease(self, key, build, *, refresh=False):
        if key is None:
            yield ThermalState(build())
            return
        with self._changed:
            while key in self._busy:
                check_solver_cancelled()
                self._changed.wait(0.1)
            self._busy.add(key)
            generation = self._generation
            state, used = self._idle.pop(key, (None, 0))
            self.bytes -= used
        retain = False
        try:
            if refresh or state is None:
                state = ThermalState(build())
            yield state
            used = state.retained_bytes()
            cap = min(self.max_bytes, int(psutil.virtual_memory().available) // 3)
            if used > cap and state.model._amg_hierarchy is not None:
                # Keep the solved field and the expensive physical operator
                # when the optional multigrid workspace cannot stay resident.
                state.model._amg_precond = None
                state.model._amg_hierarchy = None
                state.model._amg_shape = None
                used = state.retained_bytes()
            retain = used <= cap
        finally:
            with self._changed:
                self._busy.remove(key)
                self._changed.notify_all()
                if retain and generation == self._generation:
                    self._idle[key] = state, used
                    self.bytes += used
                    while len(self._idle) > self.capacity or self.bytes > cap:
                        _, (_, amount) = self._idle.popitem(last=False)
                        self.bytes -= amount


def initial_board_rise(model: CachedThermalModel, power_w: float) -> np.ndarray | None:
    """Estimate only the first boundary iterate. The solver evaluates both
    board faces and every package at their own local temperatures as usual.
    """
    mats = model.materials
    zero_conv = (
        not mats.use_temp_dependent_convection
        and mats.airflow_m_per_s is None
        and mats.forced_h_conv_top_override_w_per_m2k is None
        and mats.forced_h_conv_bottom_override_w_per_m2k is None
        and float(mats.h_conv_top_w_per_m2k) == 0.0
        and float(mats.h_conv_bottom_w_per_m2k) == 0.0
    )
    if zero_conv:
        if not (mats.include_radiation and mats.emissivity > 0.0):
            return None
        from eprjphys.core.units import STEFAN_BOLTZMANN
        from eprjphys.solvers.thermal_25d import CELSIUS_TO_KELVIN

        area_cells = (
            float(model.board_area_fraction.sum())
            if model.board_area_fraction is not None
            else float(model.ny * model.nx)
        )
        area = max(model.cell_area_m2 * area_cells, 1.0e-12)
        t_amb_k = float(model.ambient_temp_c) + CELSIUS_TO_KELVIN
        t_rad_c = (
            float(mats.radiation_sink_temp_c)
            if mats.radiation_sink_temp_c is not None
            else float(model.ambient_temp_c)
        )
        t_rad_k = t_rad_c + CELSIUS_TO_KELVIN
        denom = max(2.0 * float(mats.emissivity) * STEFAN_BOLTZMANN * area, 1.0e-18)
        t_est_k = (max(float(power_w), 0.0) / denom + t_rad_k**4) ** 0.25
        return np.full(model.n_total, t_est_k - t_amb_k, dtype=np.float64)
    if model.n_grid < 30_000:
        return None
    area = model.cell_area_m2 * model.board_area_fraction.sum()
    return np.full(model.n_total, min(80., power_w / max(28. * area, 1.e-12)))


def prolong_temperature(coarse: Thermal25DResult, model: CachedThermalModel):
    """Bilinear interpolation in physical cell-centre coordinates on each layer."""
    if coarse.layer_names != model.layer_names:
        return None
    y = (model.y_coords_mm - coarse.y_coords_mm[0]) / coarse.dy_mm
    x = (model.x_coords_mm - coarse.x_coords_mm[0]) / coarse.dx_mm
    coords = np.array(np.broadcast_arrays(y[:, None], x[None, :]))
    temp = np.empty((model.n_layers, model.ny, model.nx))
    for dest, src in zip(temp, coarse.temperature_c, strict=True):
        map_coordinates(src, coords, output=dest, order=1, mode="nearest")
    return temp


def prolong_delta(coarse: Thermal25DResult, model: CachedThermalModel):
    """Transfer package temperatures by reference and split islands by parent cell."""
    field = prolong_temperature(coarse, model)
    if field is None:
        return None
    delta = np.zeros(model.n_total)
    delta[: model.n_grid] = field.ravel()
    delta[model.sec_all_nodes] = field.reshape(model.n_layers, -1)[
        model.sec_all_layers, model.sec_all_cells
    ]
    junctions = {
        dev.refdes: dev.junction_temp_c for dev in coarse.device_results
        if dev.junction_temp_c is not None
    }
    for spec in model.junction_specs:
        delta[spec.node_idx] = junctions.get(spec.refdes, model.ambient_temp_c)
    delta -= model.ambient_temp_c
    return delta
