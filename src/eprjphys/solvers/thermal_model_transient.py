"""Transient integration, node heat capacity, and self-Rth computation for CachedThermalModel."""

from __future__ import annotations

import math
import os
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import numpy as np

from eprjphys.core.units import CU_ALPHA_20C, mm_to_m
from eprjphys.solvers.parallel_linalg import _is_nested_pool_context
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_3d_voxel import RHO_CP_PACKAGE_J_PER_M3K
from eprjphys.solvers.thermal_linear import MIB, amg_block_preconditioner, port_panel_width, solve_panel
from eprjphys.solvers.thermal_specs import (
    RHO_CP_CU_J_PER_M3K,
    RHO_CP_FR4_J_PER_M3K,
    Thermal25DResult,
    TransientThermal25DResult,
)
from eprjphys.solvers.thermal_waveforms import (
    _first_crossing_time_s,
    build_piecewise_uniform_time_grid,
    estimate_junction_capacitance_j_per_k,
    evaluate_power_waveform,
    extract_waveform_breakpoints,
)


def compute_device_self_rth(self) -> dict[str, float]:
    """Return the diagonal of Q.T @ A_work^-1 @ Q (frozen secant boundary).

    The off-diagonals are receiver-by-source K/W. This is not the
    derivative of convection/radiation with respect to temperature.
    """
    matrix = getattr(self, "_last_converged_matrix", None)
    count = len(self.port_refs)
    if matrix is None or not count:
        return {}
    if self.thermal_resistance_matrix is None:
        q = self.heat_injection
        if self._last_converged_clamped:
            q = q[self._last_converged_free, :].tocsc()
        n = matrix.shape[0]
        response = np.zeros((count, count))
        if n:
            width = port_panel_width(n, count)
            use_schur_panel = (
                self._schur_hierarchy is not None
                and self._schur_shape == matrix.shape
                and self._schur_hierarchy.try_update_diagonal(matrix)
            )
            apply = None
            if not use_schur_panel:
                if self._lu_factor is not None and self._lu_shape == matrix.shape:
                    apply = self._lu_factor.solve
                else:
                    if self._amg_hierarchy is None or self._amg_shape != matrix.shape:
                        self._build_amg(matrix)
                    if width == 1 and self._amg_precond is not None:
                        def apply(b):
                            return self._amg_precond.matvec(b[:, 0]).reshape(-1, 1)
                    else:
                        apply = amg_block_preconditioner(self._amg_hierarchy)
            # For a single isolated source the converged temperature
            # rise divided by watts is already an excellent A^-1 q.
            # The same true residual check still applies to this guess.
            warm = self._port_solutions
            if self._single_port_w > 0:
                warm = self._last_delta_t_flat[:, None] / self._single_port_w
            for start in range(0, count, width):
                check_solver_cancelled()
                cols = slice(start, start + width)
                rhs = q[:, cols].toarray(order="C")
                initial = warm if warm is not None and warm.shape == rhs.shape else None
                if use_schur_panel and self._schur_hierarchy is not None:
                    try:
                        cpu_n = os.cpu_count() or 1
                        rth_workers = (
                            1
                            if (_is_nested_pool_context() or rhs.shape[1] <= 1 or cpu_n < 4)
                            else min(rhs.shape[1], 4, max(1, cpu_n // 2 - 1))
                        )
                        solved, _, _ = self._schur_hierarchy.solve_exact_columns(
                            matrix, rhs, initial, 250, 1.0e-7, rth_workers
                        )
                        # Enforce solve_panel's full-system, per-column contract.
                        residual = np.linalg.norm(matrix @ solved - rhs, axis=0)
                        tolerance = np.maximum(1e-12, 1e-7 * np.linalg.norm(rhs, axis=0))
                        if not np.all(residual <= tolerance):
                            raise ArithmeticError("Thermal port Schur residual too large")
                    except ArithmeticError:
                        if self._amg_hierarchy is None or self._amg_shape != matrix.shape:
                            self._build_amg(matrix)
                        apply = amg_block_preconditioner(self._amg_hierarchy)
                        use_schur_panel = False
                        solved = solve_panel(matrix, rhs, apply, initial)
                else:
                    assert apply is not None
                    solved = solve_panel(matrix, rhs, apply, initial)
                response[:, cols] = q.T @ solved
                if width == count and solved.nbytes <= 32 * MIB:
                    self._port_solutions = solved
        self.thermal_resistance_matrix = response
    diagonal = self.thermal_resistance_matrix.diagonal()
    return {
        ref: max(float(r), 1.e-6)
        for ref, r in zip(self.port_refs, diagonal, strict=True)
    }


def build_node_heat_capacity(
    self,
    *,
    rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
    junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
    use_default_junction_capacitance: bool = True,
) -> np.ndarray:
    if not math.isfinite(rho_cp_cu_j_per_m3k) or rho_cp_cu_j_per_m3k <= 0.0:
        raise ValueError("rho_cp_cu_j_per_m3k must be positive and finite.")
    if not math.isfinite(rho_cp_fr4_j_per_m3k) or rho_cp_fr4_j_per_m3k <= 0.0:
        raise ValueError("rho_cp_fr4_j_per_m3k must be positive and finite.")
    if self.node_vol_cu_m3 is not None and self.node_vol_fr4_m3 is not None:
        cap = (
            float(rho_cp_cu_j_per_m3k) * self.node_vol_cu_m3
            + float(rho_cp_fr4_j_per_m3k) * self.node_vol_fr4_m3
        )
    else:
        cap = np.zeros(self.n_total, dtype=np.float64)
        t_b = mm_to_m(self.default_board_thickness_mm) / max(self.n_layers, 1)
        cap[: self.n_grid] = float(rho_cp_fr4_j_per_m3k) * self.cell_area_m2 * t_b

    if self.solid_heat_cap_j_per_k is not None:
        cap += self.solid_heat_cap_j_per_k

    if isinstance(junction_capacitance_j_per_k, Mapping):
        for junc in self.junction_specs:
            raw_cj = junction_capacitance_j_per_k.get(junc.refdes)
            if raw_cj is not None:
                c_j = float(raw_cj)
            elif junc.package_capacitance_j_per_k is not None:
                c_j = float(junc.package_capacitance_j_per_k)
            elif junc.solid_attached and junc.body_area_m2 > 0.0:
                pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
            elif use_default_junction_capacitance:
                c_j = estimate_junction_capacitance_j_per_k(junc.package_family, junc.body_area_m2)
            else:
                c_j = 0.0
            if not math.isfinite(c_j) or c_j < 0.0:
                raise ValueError(
                    f"Junction capacitance for {junc.refdes!r} must be non-negative finite."
                )
            cap[junc.node_idx] = c_j
    elif junction_capacitance_j_per_k is None:
        for junc in self.junction_specs:
            if junc.package_capacitance_j_per_k is not None:
                c_j = float(junc.package_capacitance_j_per_k)
            elif junc.solid_attached and junc.body_area_m2 > 0.0:
                pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
            elif use_default_junction_capacitance:
                c_j = estimate_junction_capacitance_j_per_k(junc.package_family, junc.body_area_m2)
            else:
                c_j = 0.0
            if not math.isfinite(c_j) or c_j < 0.0:
                raise ValueError(
                    f"Junction capacitance for {junc.refdes!r} must be non-negative finite."
                )
            cap[junc.node_idx] = c_j
    else:
        c_j_default = float(junction_capacitance_j_per_k)
        if not math.isfinite(c_j_default) or c_j_default < 0.0:
            raise ValueError("junction_capacitance_j_per_k must be non-negative finite.")
        for junc in self.junction_specs:
            if c_j_default > 0.0:
                c_j = c_j_default
            elif junc.package_capacitance_j_per_k is not None:
                c_j = float(junc.package_capacitance_j_per_k)
            elif junc.solid_attached and junc.body_area_m2 > 0.0:
                pkg_h_m = min(1.5e-3, 0.35 * math.sqrt(max(junc.body_area_m2, 1.0e-6)))
                c_j = RHO_CP_PACKAGE_J_PER_M3K * junc.body_area_m2 * pkg_h_m
            else:
                c_j = 0.0
            cap[junc.node_idx] = c_j
    if self.voxel_network is not None and self.voxel_network.n_voxels > 0:
        s0 = self.voxel_network.start_node_idx
        s1 = s0 + self.voxel_network.n_voxels
        cap[s0:s1] = self.voxel_network.voxel_cap_j_per_k
    return cap


def solve_transient_model(
    self,
    *,
    duration_s: float | None = None,
    dt_s: float | None = None,
    n_steps: int | None = None,
    time_points_s: Sequence[float] | np.ndarray | None = None,
    time_grid_mode: str = "uniform",
    joule_power_map_w: np.ndarray | Callable[[float], np.ndarray | None] | None = None,
    power_scale: float | Callable[[float], float] = 1.0,
    device_power_scale: (
        Mapping[str, float | Callable[[float], float]]
        | Callable[[float], Mapping[str, float]]
        | None
    ) = None,
    device_waveforms: Mapping[str, Mapping[str, Any]] | None = None,
    joule_power_scale: float | Callable[[float], float] | None = None,
    joule_ref_temp_c: np.ndarray | float | None = None,
    joule_temp_coeff_per_k: float = CU_ALPHA_20C,
    initial_temp_c: np.ndarray | float | None = None,
    initial_junction_temp_c: Mapping[str, float] | float | None = None,
    rho_cp_cu_j_per_m3k: float = RHO_CP_CU_J_PER_M3K,
    rho_cp_fr4_j_per_m3k: float = RHO_CP_FR4_J_PER_M3K,
    junction_capacitance_j_per_k: float | Mapping[str, float] | None = None,
    use_default_junction_capacitance: bool = True,
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 6,
    top_n_hotspots: int | None = None,
    record_snapshots: bool = False,
    max_snapshots: int | None = None,
) -> TransientThermal25DResult:
    """Backward-Euler transient / pulsed 2.5D thermal FVM: (C/dt + G(T)) dT^{n+1} = (C/dt) dT^n + P(t^{n+1})."""
    if time_points_s is not None:
        raw_t = np.asarray(time_points_s, dtype=np.float64).ravel()
        if raw_t.size == 0 or not np.all(np.isfinite(raw_t)):
            raise ValueError("time_points_s must be non-empty and finite.")
        if raw_t[0] < 0.0:
            raise ValueError("time_points_s must be non-negative.")
        times_s = np.r_[0.0, raw_t] if raw_t[0] > 0.0 else raw_t.copy()
        if len(times_s) < 2 or np.any(np.diff(times_s) <= 0.0):
            raise ValueError("time_points_s must be strictly increasing with at least one step > 0.")
    else:
        if duration_s is None or not math.isfinite(duration_s) or duration_s <= 0.0:
            raise ValueError("duration_s must be positive and finite when time_points_s is omitted.")
        breakpoints: list[float] = []
        if device_waveforms:
            for wf in device_waveforms.values():
                breakpoints.extend(extract_waveform_breakpoints(wf, float(duration_s)))
        times_s = build_piecewise_uniform_time_grid(
            float(duration_s),
            dt_s=dt_s,
            n_steps=n_steps,
            time_grid_mode=time_grid_mode,
            breakpoints_s=breakpoints,
        )

    cap_vec = self._build_node_heat_capacity_j_per_k(
        rho_cp_cu_j_per_m3k=rho_cp_cu_j_per_m3k,
        rho_cp_fr4_j_per_m3k=rho_cp_fr4_j_per_m3k,
        junction_capacitance_j_per_k=junction_capacitance_j_per_k,
        use_default_junction_capacitance=use_default_junction_capacitance,
    )
    total_cap = float(np.sum(cap_vec))

    if initial_temp_c is None:
        t0_grid = np.full(
            (self.n_layers, self.ny, self.nx), self.ambient_temp_c, dtype=np.float64
        )
    elif np.ndim(initial_temp_c) == 0:
        val0 = float(initial_temp_c)
        if not math.isfinite(val0):
            raise ValueError("initial_temp_c must be finite.")
        t0_grid = np.full((self.n_layers, self.ny, self.nx), val0, dtype=np.float64)
    else:
        t0_grid = np.asarray(initial_temp_c, dtype=np.float64).copy()
        if t0_grid.shape != (self.n_layers, self.ny, self.nx):
            raise ValueError(
                f"initial_temp_c shape {t0_grid.shape} != {(self.n_layers, self.ny, self.nx)}."
            )
        if not np.all(np.isfinite(t0_grid)):
            raise ValueError("initial_temp_c array must contain only finite values.")

    delta_t = np.zeros(self.n_total, dtype=np.float64)
    delta_t[: self.n_grid] = (t0_grid - self.ambient_temp_c).ravel()
    if self.n_solid_voxels > 0 and initial_temp_c is not None:
        t0_solid = (
            float(initial_temp_c) if np.ndim(initial_temp_c) == 0 else float(np.mean(t0_grid))
        )
        delta_t[self.solid_node_start : self.solid_node_start + self.n_solid_voxels] = (
            t0_solid - self.ambient_temp_c
        )
    if len(self.sec_all_nodes):
        delta_t[self.sec_all_nodes] = (
            t0_grid.reshape(self.n_layers, -1)[self.sec_all_layers, self.sec_all_cells]
            - self.ambient_temp_c
        )

    for junc in self.junction_specs:
        if isinstance(initial_junction_temp_c, Mapping) and junc.refdes in initial_junction_temp_c:
            tj0 = float(initial_junction_temp_c[junc.refdes])
            if not math.isfinite(tj0):
                raise ValueError(
                    f"initial_junction_temp_c[{junc.refdes!r}] must be finite."
                )
        elif isinstance(initial_junction_temp_c, (int, float)):
            tj0 = float(initial_junction_temp_c)
            if not math.isfinite(tj0):
                raise ValueError("initial_junction_temp_c must be finite.")
        else:
            contacts = junc.cell_ids if junc.contact_nodes is None else junc.contact_nodes
            tj0 = self.ambient_temp_c + float(np.sum(junc.cell_weights * delta_t[contacts]))
        delta_t[junc.node_idx] = tj0 - self.ambient_temp_c
        for extra_idx in junc.internal_node_indices:
            delta_t[extra_idx] = tj0 - self.ambient_temp_c

    if self.voxel_network is not None and self.voxel_network.n_voxels > 0:
        s0 = self.voxel_network.start_node_idx
        s1 = s0 + self.voxel_network.n_voxels
        t0_mean = float(np.mean(t0_grid))
        delta_t[s0:s1] = t0_mean - self.ambient_temp_c

    n_pts = len(times_s)
    peak_traj = np.empty(n_pts, dtype=np.float64)
    mean_traj = np.empty(n_pts, dtype=np.float64)
    power_traj = np.zeros(n_pts, dtype=np.float64)
    storage_traj = np.zeros(n_pts, dtype=np.float64)
    balance_err_traj = np.zeros(n_pts, dtype=np.float64)
    converged_traj = np.ones(n_pts, dtype=bool)
    dev_traj: dict[str, np.ndarray] = {
        j.refdes: np.empty(n_pts, dtype=np.float64) for j in self.junction_specs
    }
    if self.voxel_network is not None:
        for vdev in self.voxel_network.devices:
            dev_traj[vdev.refdes] = np.empty(n_pts, dtype=np.float64)
    board_traj = {
        name: np.empty(n_pts, dtype=np.float64) for name in self.port_refs
    }
    solid_peak_traj: dict[str, np.ndarray] = {
        m.name: np.empty(n_pts, dtype=np.float64) for m in self.solid_meshes
    }
    for m_s, s_off in zip(self.solid_meshes, self.solid_node_offsets, strict=True):
        s_t0 = self.ambient_temp_c + delta_t[s_off : s_off + m_s.n_cells]
        solid_peak_traj[m_s.name][0] = float(np.max(s_t0))
    dev_power_traj = {
        name: np.zeros(n_pts, dtype=np.float64) for name in self.port_refs
    }

    if self.board_area_fraction is not None and np.any(self.board_area_fraction > 0.0):
        on_b = self.board_area_fraction > 0.0
        peak_traj[0] = float(np.max(t0_grid[:, on_b]))
        w_m = self.board_area_fraction[None, :, :]
        mean_traj[0] = float(np.sum(t0_grid * w_m) / (self.n_layers * float(w_m.sum())))
    else:
        peak_traj[0] = float(np.max(t0_grid))
        mean_traj[0] = float(np.mean(t0_grid))
    for junc in self.junction_specs:
        dev_traj[junc.refdes][0] = self.ambient_temp_c + float(delta_t[junc.node_idx])
    for device in (*self.junction_specs, *self.surface_specs):
        contacts = device.cell_ids if device.contact_nodes is None else device.contact_nodes
        board_traj[device.refdes][0] = self.ambient_temp_c + float(
            np.sum(device.cell_weights * delta_t[contacts])
        )
    if self.voxel_network is not None:
        for vdev in self.voxel_network.devices:
            dev_traj[vdev.refdes][0] = self.ambient_temp_c + float(
                np.max(delta_t[vdev.voxel_nodes])
            )
            if vdev.contact_pcb_nodes.size > 0:
                a_sum = float(np.sum(vdev.contact_areas_m2))
                board_traj[vdev.refdes][0] = self.ambient_temp_c + float(
                    np.sum(vdev.contact_areas_m2 * delta_t[vdev.contact_pcb_nodes])
                    / max(a_sum, 1.0e-30)
                )
            else:
                board_traj[vdev.refdes][0] = self.ambient_temp_c + float(
                    np.mean(delta_t[vdev.voxel_nodes])
                )

    if isinstance(joule_temp_coeff_per_k, bool):
        raise ValueError("joule_temp_coeff_per_k must be a finite non-negative number.")
    alpha_cu = float(joule_temp_coeff_per_k)
    if not math.isfinite(alpha_cu) or alpha_cu < 0.0:
        raise ValueError("joule_temp_coeff_per_k must be a finite non-negative number.")

    ref_temp_grid: np.ndarray | float | None = None
    if joule_ref_temp_c is not None:
        if isinstance(joule_ref_temp_c, bool):
            raise ValueError("joule_ref_temp_c must be a finite temperature or array.")
        if np.ndim(joule_ref_temp_c) == 0:
            ref_val = float(joule_ref_temp_c)
            if not math.isfinite(ref_val):
                raise ValueError("joule_ref_temp_c must be finite.")
            ref_temp_grid = ref_val
        else:
            ref_arr = np.asarray(joule_ref_temp_c, dtype=np.float64)
            if ref_arr.shape != (self.n_layers, self.ny, self.nx):
                raise ValueError(
                    f"joule_ref_temp_c shape {ref_arr.shape} != {(self.n_layers, self.ny, self.nx)}."
                )
            if not np.all(np.isfinite(ref_arr)):
                raise ValueError("joule_ref_temp_c array must contain only finite values.")
            ref_temp_grid = ref_arr

    has_per_device_power = device_power_scale is not None or bool(device_waveforms)

    def _eval_power_at(
        t_val: float,
        step_temp_c: np.ndarray | None = None,
    ) -> tuple[float, np.ndarray | None, np.ndarray | None]:
        sc = float(power_scale(t_val)) if callable(power_scale) else float(power_scale)
        if not math.isfinite(sc) or sc < 0.0:
            raise ValueError("power_scale must evaluate to a non-negative finite number.")
        if has_per_device_power:
            dyn_scales = (
                device_power_scale(t_val) if callable(device_power_scale) else None
            )
            port_p = np.empty(len(self.port_refs), dtype=np.float64)
            for idx, ref in enumerate(self.port_refs):
                dev_sc = sc
                if device_waveforms and ref in device_waveforms:
                    dev_sc *= evaluate_power_waveform(device_waveforms[ref], t_val)
                if dyn_scales is not None and ref in dyn_scales:
                    dev_sc *= float(dyn_scales[ref])
                elif isinstance(device_power_scale, Mapping) and ref in device_power_scale:
                    entry = device_power_scale[ref]
                    dev_sc *= float(entry(t_val)) if callable(entry) else float(entry)
                if not math.isfinite(dev_sc) or dev_sc < 0.0:
                    raise ValueError(
                        f"Device power scale for {ref!r} must be non-negative finite."
                    )
                port_p[idx] = float(self.port_power_w[idx]) * dev_sc
        else:
            port_p = None

        if joule_power_scale is not None:
            j_sc = (
                float(joule_power_scale(t_val))
                if callable(joule_power_scale)
                else float(joule_power_scale)
            )
            if not math.isfinite(j_sc) or j_sc < 0.0:
                raise ValueError("joule_power_scale must be non-negative finite.")
        else:
            j_sc = sc

        if callable(joule_power_map_w):
            jm = joule_power_map_w(t_val)
            j_base = None if jm is None else np.asarray(jm, dtype=np.float64)
        elif joule_power_map_w is not None:
            j_base = np.asarray(joule_power_map_w, dtype=np.float64)
        else:
            j_base = None

        if j_base is not None:
            if not np.all(np.isfinite(j_base)):
                raise ValueError("joule_power_map_w must contain only finite values.")
            if ref_temp_grid is not None and step_temp_c is not None and alpha_cu != 0.0:
                rho_scale = np.maximum(0.1, 1.0 + alpha_cu * (step_temp_c - ref_temp_grid))
                j_eff = (j_base * rho_scale) * j_sc
            else:
                j_eff = j_base * j_sc
        else:
            j_eff = None
        return sc, port_p, j_eff

    sc0, port_p0, j0 = _eval_power_at(float(times_s[0]), t0_grid)
    solid_patch_p0 = (
        float(np.sum(sc0 * self.solid_patch_rhs_w))
        if self.solid_patch_rhs_w is not None
        else 0.0
    )
    if port_p0 is not None:
        for idx, ref in enumerate(self.port_refs):
            dev_power_traj[ref][0] = float(port_p0[idx])
        power_traj[0] = (
            float(np.sum(port_p0))
            + solid_patch_p0
            + (float(np.sum(j0)) if j0 is not None else 0.0)
        )
    else:
        for idx, ref in enumerate(self.port_refs):
            dev_power_traj[ref][0] = float(self.port_power_w[idx]) * sc0
        power_traj[0] = (
            float(np.sum(self.device_power_map_w)) * sc0
            + sum(j.power_w for j in self.junction_specs) * sc0
            + (sum(d.power_w for d in self.voxel_network.devices) * sc0 if self.voxel_network is not None else 0.0)
            + solid_patch_p0
            + (float(np.sum(j0)) if j0 is not None else 0.0)
        )

    # Determine which step indices to record as snapshots when bounded by max_snapshots.
    snap_step_set: set[int] | None = None
    if record_snapshots:
        if max_snapshots is not None:
            cap_snaps = max(0, int(max_snapshots))
            if cap_snaps == 0:
                snap_step_set = set()
            elif n_pts - 1 <= cap_snaps:
                snap_step_set = set(range(1, n_pts))
            else:
                idxs = np.unique(
                    np.round(np.linspace(1, n_pts - 1, cap_snaps)).astype(int)
                )
                snap_step_set = {int(i) for i in idxs}
        else:
            snap_step_set = set(range(1, n_pts))

    # Isolate transient C/dt preconditioner from steady-state factorizations.
    saved_lu = (self._lu_factor, self._lu_precond, self._lu_shape)
    saved_amg = (self._amg_precond, self._amg_shape, self._amg_hierarchy)
    saved_schur = (self._schur_hierarchy, self._schur_shape)
    saved_delta = self._last_delta_t_flat
    saved_h = self._last_min_h_eff_w_per_m2k
    self._lu_factor = None
    self._lu_precond = None
    self._lu_shape = None
    self._amg_precond = None
    self._amg_shape = None
    self._amg_hierarchy = None
    self._schur_hierarchy = None
    self._schur_shape = None

    snapshots: list[Thermal25DResult] = []
    snapshot_times: list[float] = []
    last_res: Thermal25DResult | None = None
    last_dt: float | None = None
    last_bucket: int | None = None
    precond_builds = 0
    max_precond_buckets = 2 if self.n_total >= 100_000 else 4
    log_dt_ratio = math.log(1.25)
    precond_cache: OrderedDict[int, tuple[Any, ...]] = OrderedDict()
    try:
        for k in range(1, n_pts):
            check_solver_cancelled()
            t_next = float(times_s[k])
            dt_step = float(times_s[k] - times_s[k - 1])
            if (
                last_dt is not None
                and last_bucket is not None
                and math.isclose(dt_step, last_dt, rel_tol=1.0e-9)
            ):
                dt_bucket = last_bucket
            else:
                dt_bucket = round(math.log(max(dt_step, 1.0e-300)) / log_dt_ratio)
            last_dt = dt_step
            last_bucket = dt_bucket
            cached_state = precond_cache.get(dt_bucket)
            if cached_state is not None:
                precond_cache.move_to_end(dt_bucket)
                (
                    self._lu_factor,
                    self._lu_precond,
                    self._lu_shape,
                    self._amg_precond,
                    self._amg_shape,
                    self._amg_hierarchy,
                    self._schur_hierarchy,
                    self._schur_shape,
                ) = cached_state
            else:
                self._lu_factor = None
                self._lu_precond = None
                self._lu_shape = None
                self._amg_precond = None
                self._amg_shape = None
                self._amg_hierarchy = None
                self._schur_hierarchy = None
                self._schur_shape = None
            prev_precond = (self._lu_factor, self._amg_hierarchy, self._schur_hierarchy)
            c_over_dt = cap_vec / dt_step
            step_temp_c = (
                self.ambient_temp_c
                + delta_t[: self.n_grid].reshape((self.n_layers, self.ny, self.nx))
            )
            sc_k, port_p_k, j_k = _eval_power_at(t_next, step_temp_c)
            is_final = k == n_pts - 1
            keep_snap = snap_step_set is not None and k in snap_step_set
            step_res = self.solve_with_joule(
                joule_power_map_w=j_k,
                rad_tol_c=rad_tol_c,
                rad_max_iter=rad_max_iter,
                top_n_hotspots=(
                    top_n_hotspots
                    if (is_final or keep_snap)
                    else 0
                ),
                _cap_over_dt=c_over_dt,
                _prev_delta_t=delta_t,
                _power_scale=sc_k,
                _port_power_w=port_p_k,
                _initial_delta_t_full=delta_t,
            )
            cur_precond = (self._lu_factor, self._amg_hierarchy, self._schur_hierarchy)
            has_precond = any(p is not None for p in cur_precond)
            if cur_precond != prev_precond and has_precond:
                precond_builds += 1
            if has_precond:
                precond_cache[dt_bucket] = (
                    self._lu_factor,
                    self._lu_precond,
                    self._lu_shape,
                    self._amg_precond,
                    self._amg_shape,
                    self._amg_hierarchy,
                    self._schur_hierarchy,
                    self._schur_shape,
                )
                precond_cache.move_to_end(dt_bucket)
                while len(precond_cache) > max_precond_buckets:
                    precond_cache.popitem(last=False)
            elif dt_bucket in precond_cache:
                del precond_cache[dt_bucket]
            delta_t = self._last_delta_t_flat.copy()
            peak_traj[k] = step_res.peak_temp_c
            mean_traj[k] = step_res.mean_temp_c
            power_traj[k] = step_res.total_power_w
            storage_traj[k] = step_res.storage_heat_w
            balance_err_traj[k] = step_res.heat_balance_error_w
            converged_traj[k] = bool(step_res.boundary_converged)
            for dr in step_res.device_results:
                board_traj[dr.refdes][k] = dr.board_temp_c
                dev_power_traj[dr.refdes][k] = dr.power_w
                if dr.junction_temp_c is not None:
                    dev_traj[dr.refdes][k] = dr.junction_temp_c
            for s_name, s_res in step_res.solid_results.items():
                solid_peak_traj[s_name][k] = s_res.peak_temp_c
            if keep_snap:
                snapshots.append(step_res)
                snapshot_times.append(t_next)
            last_res = step_res
    finally:
        precond_cache.clear()
        self._lu_factor, self._lu_precond, self._lu_shape = saved_lu
        self._amg_precond, self._amg_shape, self._amg_hierarchy = saved_amg
        self._schur_hierarchy, self._schur_shape = saved_schur
        self._last_delta_t_flat = saved_delta
        self._last_min_h_eff_w_per_m2k = saved_h

    assert last_res is not None
    peak_junc_map: dict[str, float] = {
        ref: float(np.max(arr)) for ref, arr in dev_traj.items()
    }
    peak_board_map: dict[str, float] = {
        ref: float(np.max(arr)) for ref, arr in board_traj.items()
    }
    worst_margin_map: dict[str, float | None] = {}
    t_reach_map: dict[str, float | None] = {}
    for junc in self.junction_specs:
        if junc.tj_max_c is not None:
            worst_margin_map[junc.refdes] = float(junc.tj_max_c - peak_junc_map[junc.refdes])
            t_reach_map[junc.refdes] = _first_crossing_time_s(
                times_s, dev_traj[junc.refdes], junc.tj_max_c
            )
        else:
            worst_margin_map[junc.refdes] = None
            t_reach_map[junc.refdes] = None
    for surf in self.surface_specs:
        if surf.tj_max_c is not None:
            worst_margin_map[surf.refdes] = float(surf.tj_max_c - peak_board_map[surf.refdes])
            t_reach_map[surf.refdes] = _first_crossing_time_s(
                times_s, board_traj[surf.refdes], surf.tj_max_c
            )
        else:
            worst_margin_map[surf.refdes] = None
            t_reach_map[surf.refdes] = None
    if self.voxel_network is not None:
        for vdev in self.voxel_network.devices:
            if vdev.tj_max_c is not None:
                worst_margin_map[vdev.refdes] = float(
                    vdev.tj_max_c - peak_junc_map[vdev.refdes]
                )
                t_reach_map[vdev.refdes] = _first_crossing_time_s(
                    times_s, dev_traj[vdev.refdes], vdev.tj_max_c
                )
            else:
                worst_margin_map[vdev.refdes] = None
                t_reach_map[vdev.refdes] = None

    return TransientThermal25DResult(
        times_s=times_s,
        peak_temp_c=peak_traj,
        peak_temp_rise_c=peak_traj - self.ambient_temp_c,
        mean_temp_c=mean_traj,
        total_power_w=power_traj,
        device_junction_temps_c=dev_traj,
        device_board_temps_c=board_traj,
        solid_peak_temps_c=solid_peak_traj,
        total_heat_capacity_j_per_k=total_cap,
        final_result=last_res,
        snapshots=snapshots,
        storage_heat_w=storage_traj,
        heat_balance_error_w=balance_err_traj,
        boundary_converged=converged_traj,
        device_powers_w=dev_power_traj,
        snapshot_times_s=np.asarray(snapshot_times, dtype=np.float64),
        preconditioner_builds=precond_builds,
        device_peak_junction_temp_c=peak_junc_map,
        device_peak_board_temp_c=peak_board_map,
        device_worst_margin_c=worst_margin_map,
        device_t_reach_tj_max_s=t_reach_map,
    )
