"""Linear and nonlinear steady/step solver stages for CachedThermalModel."""

from __future__ import annotations

import math
import sys

import numpy as np
from scipy.sparse import coo_matrix, csr_matrix
from scipy.sparse.csgraph import connected_components as _connected_components
from scipy.sparse.linalg import LinearOperator as _LinearOperator
from scipy.sparse.linalg import cg as _default_scipy_cg
from scipy.sparse.linalg import splu as _default_scipy_splu

from eprjphys.core.units import mm_to_m
from eprjphys.solvers.parallel_linalg import (
    _BuiltinSchurStencilHierarchy,
    _extract_3d_stencil_arrays,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_3d_voxel import FACE_ORIENT_DOWN, FACE_ORIENT_UP
from eprjphys.solvers.thermal_convection import (
    _blend_mixed_convection_h,
    _default_convection_char_length_m,
    ipc2152_natural_convection_h,
    pcb_forced_convection_h,
    pcb_natural_convection_h,
)
from eprjphys.solvers.thermal_linear import GridFactor, direct_fits
from eprjphys.solvers.thermal_model_post import assemble_thermal_result
from eprjphys.solvers.thermal_specs import CELSIUS_TO_KELVIN, STEFAN_BOLTZMANN, Thermal25DResult


def _get_scipy_cg():
    facade = sys.modules.get("eprjphys.solvers.thermal_25d")
    if facade is not None:
        fn = getattr(facade, "_scipy_cg", None)
        if fn is not None:
            return fn
    return _default_scipy_cg


def _get_scipy_splu():
    facade = sys.modules.get("eprjphys.solvers.thermal_25d")
    if facade is not None:
        fn = getattr(facade, "_scipy_splu", None)
        if fn is not None:
            return fn
    return _default_scipy_splu


def solve_spd_system(
    self,
    matrix: csr_matrix,
    rhs: np.ndarray,
    *,
    x0: np.ndarray | None = None,
    rtol_override: float | None = None,
) -> tuple[np.ndarray, str, float]:
    """Solve SPD thermal linear system via cached LU-preconditioned CG or Ruge-Stuben AMG."""
    n = int(matrix.shape[0])
    if n == 0:
        return np.zeros(0, dtype=np.float64), "spsolve", 0.0
    rhs_arr = np.asarray(rhs, dtype=np.float64)
    rhs_norm = float(np.linalg.norm(rhs_arr))
    if rhs_norm == 0.0:
        return np.zeros(n, dtype=np.float64), "spsolve", 0.0
    rtol = float(rtol_override if rtol_override is not None else self._spd_solver.rtol)

    # Fast Red-Black Z-Line Schur Complement + 3D Multigrid on rectangular >=30k grids
    # (eliminates vertical stackup anisotropy in-place and updates radiation diagonals in O(N)).
    if (
        self.solver in {"auto", "pcg"}
        and n >= 30_000
        and n == self.n_total
        and len(self.sec_all_nodes) == 0
        and self.n_solid_voxels == 0
        and self.n_voxel_nodes == 0
        and not self._has_multi_node
        and self._n_pkg_nodes <= 64
    ):
        hier = self._schur_hierarchy
        if hier is None or self._schur_shape != matrix.shape or not hier.try_update_diagonal(
            matrix
        ):
            st = _extract_3d_stencil_arrays(matrix)
            hier = None
            if st is not None:
                try:
                    # Coarse LU can fail even when the full operator is usable.
                    hier = _BuiltinSchurStencilHierarchy(matrix, st)
                except (RuntimeError, ArithmeticError):
                    hier = None
            self._schur_hierarchy = hier
            self._schur_shape = matrix.shape if hier is not None else None
        if hier is not None:
            try:
                sol, _iters, _rel_err = hier._solve_one_exact(
                    matrix, rhs_arr, x0, 200, rtol
                )
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                if np.all(np.isfinite(sol)) and res_norm <= max(
                    1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12)
                ):
                    return sol, "pcg", res_norm
            except ArithmeticError:
                self._schur_hierarchy = None
                self._schur_shape = None

    # Split foil adds irregular secondary nodes. MMD on A + A.T can create
    # very dense fronts there. COLAMD changes only the elimination order.
    # Keep the regular-grid ordering for models without split cells.
    ordering = (
        "COLAMD" if (len(self.sec_all_nodes) or self.n_solid_voxels) else "MMD_AT_PLUS_A"
    )
    geometric = (
        n >= 30_000
        and self.n_solid_voxels == 0
        and (isinstance(self._lu_factor, GridFactor) or direct_fits(self, n))
    )
    if self.solver in {"auto", "spsolve", "direct"} and (
        geometric or n < 30_000 or (self.solver != "auto" and n <= 135_000)
    ):
        rebuilt_lu = False
        if self._lu_factor is None or self._lu_shape != matrix.shape:
            try:
                lu = (GridFactor(self, matrix) if geometric
                      else _get_scipy_splu()(matrix.tocsc(), permc_spec=ordering))
                self._lu_factor = lu
                self._lu_precond = _LinearOperator((n, n), matvec=lu.solve, dtype=np.float64)
                self._lu_shape = matrix.shape
                rebuilt_lu = True
            except Exception:
                self._lu_factor = None
                self._lu_precond = None
                self._lu_shape = None
        if self._lu_factor is not None:
            if rebuilt_lu:
                sol = np.asarray(self._lu_factor.solve(rhs_arr), dtype=np.float64)
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                if np.all(np.isfinite(sol)) and res_norm <= max(1.0e-10, 1.0e-7 * rhs_norm):
                    return sol, "spsolve", res_norm
            else:
                sol, info = _get_scipy_cg()(
                    matrix,
                    rhs_arr,
                    x0=x0,
                    M=self._lu_precond,
                    rtol=rtol,
                    atol=0.0,
                    maxiter=30,
                )
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                if (
                    info == 0
                    and np.all(np.isfinite(sol))
                    and res_norm <= max(1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12))
                ):
                    return np.asarray(sol, dtype=np.float64), "spsolve", res_norm
                # Diagonal shifted too far; refactor on current matrix once.
                try:
                    lu = (GridFactor(self, matrix) if geometric
                          else _get_scipy_splu()(matrix.tocsc(), permc_spec=ordering))
                    self._lu_factor = lu
                    self._lu_precond = _LinearOperator(
                        (n, n), matvec=lu.solve, dtype=np.float64
                    )
                    self._lu_shape = matrix.shape
                    sol = np.asarray(lu.solve(rhs_arr), dtype=np.float64)
                    res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                    if np.all(np.isfinite(sol)) and res_norm <= max(1e-10, 1e-7 * rhs_norm):
                        return sol, "spsolve", res_norm
                except Exception:
                    pass

    use_amg = self.solver in {"auto", "pyamg"} and n >= self.amg_threshold
    if use_amg:
        try:
            import pyamg  # type: ignore[import-untyped]
        except ImportError:
            pyamg = None
        if pyamg is not None:
            # A forward sweep on descent and its adjoint on ascent keep
            # the V-cycle symmetric for CG. Avoid two symmetric sweeps
            # per level. Rebuild with the conservative defaults on failure.
            if self._amg_precond is None or self._amg_shape != matrix.shape:
                self._build_amg(matrix)
            sol, info = _get_scipy_cg()(
                matrix,
                rhs_arr,
                x0=x0,
                M=self._amg_precond,
                rtol=rtol,
                atol=0.0,
                maxiter=120,
                callback=lambda _: check_solver_cancelled(),
            )
            res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
            acceptable = (info == 0) and (
                res_norm <= max(1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12))
            )
            if not acceptable:
                ml = pyamg.ruge_stuben_solver(matrix.tocsr())
                self._amg_hierarchy = ml
                self._amg_precond = ml.aspreconditioner(cycle="V")
                self._amg_shape = matrix.shape
                sol, info = _get_scipy_cg()(
                    matrix,
                    rhs_arr,
                    x0=sol if np.all(np.isfinite(sol)) else x0,
                    M=self._amg_precond,
                    rtol=rtol,
                    atol=0.0,
                    maxiter=250,
                    callback=lambda _: check_solver_cancelled(),
                )
                res_norm = float(np.linalg.norm(rhs_arr - matrix @ sol))
                acceptable = info == 0 and res_norm <= max(
                    1.0e-12, 50.0 * rtol * max(rhs_norm, 1.0e-12)
                )
            if acceptable and np.all(np.isfinite(sol)):
                return np.asarray(sol, dtype=np.float64), "pyamg", res_norm
    if n > 200_000 and self.solver == "auto":
        raise RuntimeError("Large thermal grid did not converge with the AMG preconditioner")
    return self._spd_solver.solve(
        matrix,
        rhs,
        solver=self.solver,
        amg_threshold=self.amg_threshold,
        x0=x0,
    )


def solve_with_joule_model(
    self,
    joule_power_map_w: np.ndarray | None = None,
    *,
    initial_temp_c: np.ndarray | None = None,
    rad_tol_c: float = 1.0e-3,
    rad_max_iter: int = 24,
    top_n_hotspots: int | None = None,
    _cap_over_dt: np.ndarray | None = None,
    _prev_delta_t: np.ndarray | None = None,
    _power_scale: float = 1.0,
    _port_power_w: np.ndarray | None = None,
    _initial_delta_t_full: np.ndarray | None = None,
    _refinement: bool = False,
    _feedback_update: bool = False,
    _fragment_w: np.ndarray | None = None,
) -> Thermal25DResult:
    """Solve steady-state (or single Backward-Euler step) temperature field."""
    n_junc = len(self.junction_specs)
    patch_scale = float(_power_scale)
    if _port_power_w is not None:
        port_p = np.asarray(_port_power_w, dtype=np.float64).ravel()
        if port_p.shape != (len(self.port_refs),):
            raise ValueError(
                f"_port_power_w shape {port_p.shape} != {(len(self.port_refs),)}."
            )
        if not np.all(np.isfinite(port_p)) or np.any(port_p < 0.0):
            raise ValueError("_port_power_w must contain non-negative finite values.")
        power_map_w = np.zeros((self.n_layers, self.ny, self.nx), dtype=np.float64)
        power_map_flat = power_map_w.ravel()
        for s_idx, surf in enumerate(self.surface_specs):
            np.add.at(power_map_flat, surf.cell_ids, float(port_p[n_junc + s_idx]) * surf.cell_weights)
    else:
        port_p = patch_scale * self.port_power_w
        power_map_w = self.device_power_map_w * patch_scale
    if joule_power_map_w is not None:
        j_map = np.asarray(joule_power_map_w, dtype=np.float64)
        if j_map.shape != (self.n_layers, self.ny, self.nx):
            raise ValueError(
                f"joule_power_map_w shape {j_map.shape} does not match grid "
                f"{(self.n_layers, self.ny, self.nx)}."
            )
        power_map_w = power_map_w + j_map

    rhs = self.heat_injection @ port_p
    if joule_power_map_w is not None:
        rhs[:self.n_grid] += j_map.ravel()
        if _fragment_w is not None:
            # The public raster still contains all losses. This is a transfer
            # from each primary RHS row, not an additional source.
            flat = self.sec_all_layers * (self.ny*self.nx) + self.sec_all_cells
            np.subtract.at(rhs, flat, _fragment_w)
            rhs[self.sec_all_nodes] += _fragment_w
    if self.solid_patch_rhs_w is not None:
        rhs = rhs + patch_scale * self.solid_patch_rhs_w
    solid_patch_power_w = (
        float(np.sum(patch_scale * self.solid_patch_rhs_w))
        if self.solid_patch_rhs_w is not None
        else 0.0
    )
    total_power_w = float(np.sum(power_map_w)) + sum(
        float(rhs[junc.node_idx]) for junc in self.junction_specs
    )
    voxel_port_offset = n_junc + len(self.surface_specs)
    solid_3d_power_w = (
        float(
            np.sum(
                port_p[voxel_port_offset : voxel_port_offset + len(self.voxel_network.devices)]
            )
        )
        if self.voxel_network is not None
        else 0.0
    )
    total_power_w = (
        total_power_w + solid_patch_power_w + solid_3d_power_w
    )

    if self.solid_fixed_nodes.size:
        np.add.at(
            rhs,
            self.solid_fixed_nodes,
            self.solid_fixed_g * (self.solid_fixed_temp_c - self.ambient_temp_c),
        )

    if _cap_over_dt is not None and _prev_delta_t is not None:
        rhs = rhs + _cap_over_dt * _prev_delta_t

    if _initial_delta_t_full is not None and len(_initial_delta_t_full) == self.n_total:
        delta_t_flat = np.asarray(_initial_delta_t_full, dtype=np.float64).copy()
        temp_c = self.ambient_temp_c + delta_t_flat[: self.n_grid].reshape(
            (self.n_layers, self.ny, self.nx)
        )
    else:
        if initial_temp_c is not None and np.asarray(initial_temp_c).shape == (
            self.n_layers,
            self.ny,
            self.nx,
        ):
            temp_c = np.asarray(initial_temp_c, dtype=np.float64).copy()
        else:
            temp_c = np.full(
                (self.n_layers, self.ny, self.nx), self.ambient_temp_c, dtype=np.float64
            )
        delta_t_flat = np.zeros(self.n_total, dtype=np.float64)
        delta_t_flat[: self.n_grid] = (temp_c - self.ambient_temp_c).ravel()
        if len(self.sec_all_nodes):
            delta_t_flat[self.sec_all_nodes] = (
                temp_c.reshape(self.n_layers, -1)[self.sec_all_layers, self.sec_all_cells]
                - self.ambient_temp_c
            )

    mats = self.materials
    if rad_max_iter < 1:
        raise ValueError("rad_max_iter must be positive.")
    n_rad_loops = rad_max_iter if mats.include_radiation else 1
    clamp_ids = []
    fixed = np.zeros(self.n_total, bool)
    target = np.zeros(self.n_total)
    if mats.edge_clamps:
        xx, yy = np.meshgrid(self.x_coords_mm, self.y_coords_mm)
        layer_name_to_idx = {name: i for i, name in enumerate(self.layer_names)}
        n_cells = self.ny * self.nx
        for clamp in mats.edge_clamps:
            x, y = clamp.start_mm
            u, v = np.subtract(clamp.end_mm, clamp.start_mm)
            if not (u or v) or clamp.strip_width_mm <= 0:
                raise ValueError("Invalid clamp dimensions")
            if clamp.layers is not None:
                if not clamp.layers:
                    raise ValueError("ThermalEdgeClamp.layers cannot be empty")
                unknown = [ln for ln in clamp.layers if ln not in layer_name_to_idx]
                if unknown:
                    raise ValueError(f"ThermalEdgeClamp references unknown layers: {unknown!r}")
                target_layers = tuple(layer_name_to_idx[ln] for ln in clamp.layers)
            else:
                target_layers = tuple(range(self.n_layers))
            t = np.clip(((xx - x) * u + (yy - y) * v) / (u * u + v * v), 0, 1)
            mask = np.hypot(xx - x - t * u, yy - y - t * v) <= clamp.strip_width_mm + 1e-10
            if self.board_area_fraction is not None:
                mask &= self.board_area_fraction > 0
            mask_flat = mask.ravel()
            cell_ids = np.flatnonzero(mask_flat)
            prim_parts = [li * n_cells + cell_ids for li in target_layers]
            if len(self.sec_all_nodes):
                sec_mask = (
                    np.isin(self.sec_all_layers, target_layers)
                    & mask_flat[self.sec_all_cells]
                )
                sec_ids = self.sec_all_nodes[sec_mask]
                if len(sec_ids):
                    prim_parts.append(sec_ids)
            ids = np.concatenate(prim_parts) if prim_parts else np.zeros(0, dtype=np.int64)
            if not len(ids) or fixed[ids].any():
                raise ValueError("Empty or overlapping clamp strips")
            fixed[ids] = True
            target[ids] = clamp.temperature_c - self.ambient_temp_c
            clamp_ids.append(ids)
    temp_dep_conv = bool(mats.use_temp_dependent_convection) or (
        mats.small_board_convection
        and mats.airflow_m_per_s == 0.0
        and mats.forced_h_conv_top_override_w_per_m2k is None
        and mats.forced_h_conv_bottom_override_w_per_m2k is None
    )
    small_pcb_conv = bool(mats.small_board_convection)
    conv_fn = pcb_natural_convection_h if small_pcb_conv else ipc2152_natural_convection_h
    top_orient, bot_orient = "horizontal_up", "horizontal_down"
    if mats.convection_orientation == "vertical":
        top_orient, bot_orient = "vertical", "vertical"
    elif temp_dep_conv and mats.convection_orientation != "horizontal":
        raise ValueError(
            f"Unsupported convection_orientation {mats.convection_orientation!r}; "
            "expected 'horizontal' or 'vertical'."
        )
    conv_len_m = (
        float(mats.convection_char_length_m)
        if mats.convection_char_length_m is not None and mats.airflow_m_per_s is None
        else (
            self.char_length_override_m
            if self.char_length_override_m is not None
            else _default_convection_char_length_m(
                self.x_coords_mm,
                self.y_coords_mm,
                self.dx_mm,
                self.dy_mm,
                mats.convection_orientation
                if mats.convection_orientation in {"horizontal", "vertical"}
                else "horizontal",
            )
        )
    )
    board_conv_options: dict[str, float] = {"ambient_temp_c": self.ambient_temp_c}
    if small_pcb_conv and top_orient != "vertical":
        width_mm, height_mm = self.nx * self.dx_mm, self.ny * self.dy_mm
        if self.board_area_fraction is not None:
            # Exclude grid padding. For axis-aligned rectangles retain fractional
            # edge cells. For irregular boards use the occupied grid envelope.
            frac = self.board_area_fraction
            xs = np.flatnonzero(np.any(frac > 0.0, axis=0))
            ys = np.flatnonzero(np.any(frac > 0.0, axis=1))
            if xs.size and ys.size:
                box = frac[ys[0] : ys[-1] + 1, xs[0] : xs[-1] + 1]
                width_mm, height_mm = box.shape[1] * self.dx_mm, box.shape[0] * self.dy_mm
                if np.all(box > 0.0) and box.max() == 1.0:
                    width_mm = float(box.max(axis=0).sum()) * self.dx_mm
                    height_mm = float(box.max(axis=1).sum()) * self.dy_mm
        board_conv_options["half_short_side_m"] = 0.5 * mm_to_m(min(width_mm, height_mm))
    self.half_short_side_m = board_conv_options.get("half_short_side_m")
    forced_flow_len_m: float | None = None
    if small_pcb_conv and mats.airflow_m_per_s is not None and mats.airflow_m_per_s > 0.0:
        # With no prescribed flow direction assume parallel flow along x
        # on horizontal boards, along the height on vertical boards.
        flow_len_m = mats.convection_char_length_m
        if flow_len_m is None:
            flow_len_m = mm_to_m(
                self.ny * self.dy_mm if top_orient == "vertical" else self.nx * self.dx_mm
            )
        pcb_forced_convection_h(
            mats.airflow_m_per_s, flow_len_m, ambient_temp_c=self.ambient_temp_c
        )
        forced_flow_len_m = flow_len_m
    has_forced_mode = (not temp_dep_conv) and (
        mats.airflow_m_per_s is not None
        or mats.forced_h_conv_top_override_w_per_m2k is not None
        or mats.forced_h_conv_bottom_override_w_per_m2k is not None
    )
    has_airflow = forced_flow_len_m is not None or not small_pcb_conv
    top_is_forced = has_forced_mode and (
        mats.forced_h_conv_top_override_w_per_m2k is not None
        or (has_airflow and mats.airflow_side in {"both", "top"})
    )
    bot_is_forced = has_forced_mode and (
        mats.forced_h_conv_bottom_override_w_per_m2k is not None
        or (has_airflow and mats.airflow_side in {"both", "bottom"})
    )
    single_sided_forced = has_forced_mode and (not top_is_forced or not bot_is_forced)
    if temp_dep_conv or single_sided_forced or forced_flow_len_m is not None:
        n_rad_loops = max(rad_max_iter, 30)
    elif n_junc > 0:
        n_rad_loops = max(n_rad_loops, 3)

    surf_area_m2: np.ndarray | float = (
        self.board_area_fraction * self.cell_area_m2
        if self.board_area_fraction is not None
        else self.cell_area_m2
    )
    top_prim_area = (
        self.top_prim_area_m2 if self.top_prim_area_m2 is not None else surf_area_m2
    )
    bot_prim_area = (
        self.bot_prim_area_m2 if self.bot_prim_area_m2 is not None else surf_area_m2
    )
    t_board_m = mm_to_m(self.default_board_thickness_mm)
    if self.edge_perimeter_m is not None and not (math.isfinite(t_board_m) and t_board_m > 0):
        raise ValueError("Exposed edge area requires positive finite board thickness.")
    edge_area_m2: np.ndarray | None = (
        self.edge_perimeter_m * t_board_m if self.edge_perimeter_m is not None else None
    )
    r_sub_1l = t_board_m / self.k_diel_z_bot if self.n_layers == 1 else 0.0
    def _eval_face_h_conv(
        t_face_c: np.ndarray, is_top: bool
    ) -> np.ndarray | float:
        orient = top_orient if is_top else bot_orient
        if temp_dep_conv:
            return conv_fn(
                t_face_c - self.ambient_temp_c,
                conv_len_m,
                orient,
                **board_conv_options,
            )
        if has_forced_mode:
            ov = (
                mats.forced_h_conv_top_override_w_per_m2k
                if is_top
                else mats.forced_h_conv_bottom_override_w_per_m2k
            )
            is_f = top_is_forced if is_top else bot_is_forced
            base_h = (
                mats.h_conv_top_w_per_m2k if is_top else mats.h_conv_bottom_w_per_m2k
            )
            if ov is not None:
                return float(ov)
            if is_f:
                if forced_flow_len_m is not None:
                    rise = t_face_c - self.ambient_temp_c
                    h_nat = conv_fn(
                        rise,
                        conv_len_m,
                        orient,
                        **board_conv_options,
                    )
                    h_forced = pcb_forced_convection_h(
                        mats.airflow_m_per_s or 0.0,
                        forced_flow_len_m,
                        ambient_temp_c=self.ambient_temp_c,
                        temp_rise_c=rise,
                    )
                    return _blend_mixed_convection_h(h_forced, h_nat)
                return base_h
            return conv_fn(
                t_face_c - self.ambient_temp_c,
                conv_len_m,
                orient,
                **board_conv_options,
            )
        return mats.h_conv_top_w_per_m2k if is_top else mats.h_conv_bottom_w_per_m2k

    solver_used = "spsolve"
    residual_norm = 0.0
    rad_iters = 0
    nonlinear_bc = (
        mats.include_radiation
        or temp_dep_conv
        or single_sided_forced
        or forced_flow_len_m is not None
    )
    warm_started = bool(np.any(delta_t_flat))
    projected = _refinement and warm_started and self.n_total > 125_000
    large_steady = self.n_total >= 200_000 and _cap_over_dt is None
    amb = self.ambient_temp_c
    ta = amb + CELSIUS_TO_KELVIN
    t_rad_c = (
        float(mats.radiation_sink_temp_c)
        if mats.radiation_sink_temp_c is not None
        else amb
    )
    t_rad_k = t_rad_c + CELSIUS_TO_KELVIN
    d_rad = t_rad_c - amb

    # Pre-solve singularity guard for steady-state solves: every active board
    # island must have at least one active heat-removal path.
    if _cap_over_dt is None:
        has_rad_path = bool(mats.include_radiation and mats.emissivity > 0.0)
        has_conv_path = bool(
            temp_dep_conv
            or (
                has_forced_mode
                and (
                    (mats.forced_h_conv_top_override_w_per_m2k or 0.0) > 0.0
                    or (mats.forced_h_conv_bottom_override_w_per_m2k or 0.0) > 0.0
                    or (mats.airflow_m_per_s or 0.0) > 0.0
                    or not top_is_forced
                    or not bot_is_forced
                )
            )
            or (not has_forced_mode and (mats.h_conv_top_w_per_m2k > 0.0 or mats.h_conv_bottom_w_per_m2k > 0.0))
        )
        if not has_rad_path and not has_conv_path:
            has_sink = fixed.copy()
            if self.board_sink_diag is not None:
                has_sink |= self.board_sink_diag > 0.0
            if self.chassis_diag is not None:
                has_sink |= self.chassis_diag > 0.0
            if self.solid_fixed_nodes.size:
                has_sink[self.solid_fixed_nodes] = True
            for junc in self.junction_specs:
                if (
                    junc.heatsink_rth_c_per_w is not None
                    and ((junc.theta_jc_c_per_w or 0.0) + junc.heatsink_rth_c_per_w) > 0.0
                ):
                    has_sink[junc.node_idx] = True
            if not np.any(has_sink):
                raise ValueError(
                    "Singular thermal problem: zero convection and radiation is disabled "
                    "(or emissivity=0), with no edge clamps, chassis contacts, or conductive sinks."
                )
            nz = np.abs(self.off_vals) > 0.0
            adj = csr_matrix(
                (
                    np.ones(int(np.count_nonzero(nz)), dtype=np.int8),
                    (self.off_rows[nz], self.off_cols[nz]),
                ),
                shape=(self.n_total, self.n_total),
            )
            n_comp, labels = _connected_components(adj, directed=False)
            active_nodes = np.ones(self.n_total, dtype=bool)
            if self.board_area_fraction is not None:
                pad_mask = np.tile((self.board_area_fraction <= 0.0).ravel(), self.n_layers)
                active_nodes[: self.n_grid] = ~pad_mask
            active_labels = np.unique(labels[active_nodes])
            sink_labels = set(np.unique(labels[has_sink]).tolist())
            for comp_id in active_labels:
                if int(comp_id) not in sink_labels:
                    raise ValueError(
                        "Singular thermal problem: thermally isolated board island has no "
                        "active heat-removal path (zero convection, radiation disabled, and "
                        "no edge clamp or conductive sink on that island)."
                    )


    def film(rise, area, r_area, hc_fn, emissivity: float | None = None):
        """Return physical flux and tangent at the outer surface of a series resistance.

        Solve u = s + R q(s) locally (copper rise u, exposed surface rise s).
        q_r is the exact fourth-power difference to T_rad; its derivative is 4 eps sigma T^3.
        Natural-convection h is frozen only in the global Jacobian, not in q.
        """
        eff_eps_sig = (
            (mats.emissivity if emissivity is None else emissivity) * STEFAN_BOLTZMANN
            if mats.include_radiation
            else 0.0
        )
        surf = np.asarray(rise, dtype=float)
        if r_area:
            lo = np.minimum(np.minimum(0.0, d_rad), surf)
            hi = np.maximum(np.maximum(0.0, d_rad), surf)
        for _ in range(60):
            hc = hc_fn(surf + amb)
            ts = ta + surf
            hr = eff_eps_sig * (ts + t_rad_k) * (ts * ts + t_rad_k * t_rad_k)
            slope = hc + 4 * eff_eps_sig * ts**3
            if not r_area:
                break
            err = surf + r_area * (hc * surf + hr * (surf - d_rad)) - rise
            ok = abs(err) <= 2e-12 * (1 + abs(rise) + abs(d_rad))
            if np.all(ok):
                break
            lo = np.where(err < 0, surf, lo)
            hi = np.where(err > 0, surf, hi)
            step = surf - err / (1 + r_area * slope)
            surf = np.where(ok, surf, np.where((step >= lo) & (step <= hi), step, .5*(lo+hi)))
        else:
            raise RuntimeError("Surface film balance did not converge")
        sec = (hc + hr) / (1 + r_area * (hc + hr))
        tan = slope / (1 + r_area * slope)
        q_conv = hc * surf * area
        q_rad = hr * (surf - d_rad) * area
        q_out = q_conv + q_rad
        return sec, tan, q_out, q_rad, q_conv, hc

    def boundary(rises):
        # q_b equals the physical outgoing watts at u, including coatings and affine T_rad.
        sec = np.zeros_like(rises)
        jac = np.zeros_like(rises)
        q_b = np.zeros_like(rises)
        grid = rises[:self.n_grid].reshape(temp_c.shape)
        face_conv_w = rad_w = edge_w = 0.
        h_face = []
        foot = []
        for i, (ids, area, res, ext, ea) in enumerate((
            (self.top_ids, top_prim_area, mats.coating_top_m2k_per_w,
             self.sec_top_nodes, self.sec_top_area_m2),
            (self.bot_ids, bot_prim_area, mats.coating_bottom_m2k_per_w+r_sub_1l,
             self.sec_bot_nodes, self.sec_bot_area_m2),
        )):
            def hc(t, top=i == 0):
                return _eval_face_h_conv(t, top)
            for is_main, group, aa in ((True, ids, area), (False, ext, ea)):
                if not len(group):
                    continue
                u = grid[0 if i == 0 else -1] if is_main else rises[group]
                ks, kt, q_out, qr, qc, h = film(u, aa, res, hc)
                sec[group] += np.broadcast_to(ks*aa, u.shape).ravel()
                jac[group] += np.broadcast_to(kt*aa, u.shape).ravel()
                q_b[group] += np.broadcast_to(q_out, u.shape).ravel()
                face_conv_w += float(np.sum(qc))
                rad_w += float(np.sum(qr))
                if is_main:
                    h_face.append(h)
                    foot.append(ks)

        if edge_area_m2 is not None:
            if temp_dep_conv and not (small_pcb_conv and top_orient != "vertical"):
                def edge_h(t):
                    return conv_fn(t-amb, conv_len_m if top_orient == "vertical" else t_board_m,
                                   "vertical", ambient_temp_c=amb)
            else:
                def edge_h(t):
                    return 0.5 * (h_face[0] + h_face[1])
            # Each boundary half-cell exchanges heat at its own temperature.
            for layer, ids in ((0, self.top_ids), (-1, self.bot_ids)):
                u = grid[layer]
                area = .5 * edge_area_m2
                ks, kt, q_out, _, _, _ = film(u, area, 0., edge_h)
                sec[ids] += (ks * area).ravel()
                jac[ids] += (kt * area).ravel()
                q_b[ids] += q_out.ravel()
                edge_w += float(np.sum(q_out))

        packages = np.zeros(n_junc)
        pkg_heat = np.zeros(n_junc)
        for k, junc in enumerate(self.junction_specs):
            has_ctop = junc.top_node_idx is not None
            idx = junc.top_node_idx if has_ctop else junc.node_idx
            if junc.solid_attached:
                packages[k] = 0.0
                continue
            theta = junc.theta_jc_c_per_w
            if junc.heatsink_rth_c_per_w is not None:
                res = (
                    junc.heatsink_rth_c_per_w
                    if has_ctop
                    else ((theta or 0.) + junc.heatsink_rth_c_per_w)
                )
                gs = gt = 1. / res if res > 0 else 0.
                q_pkg = gs * rises[idx]
            elif theta is not None and junc.body_area_m2 > 0.:
                bot = self.n_layers > 1 and junc.layer_idx == self.n_layers - 1
                orient = bot_orient if bot else top_orient
                length = junc.case_char_length_m if small_pcb_conv else conv_len_m
                override = (mats.forced_h_conv_bottom_override_w_per_m2k if bot else
                            mats.forced_h_conv_top_override_w_per_m2k)
                forced = bot_is_forced if bot else top_is_forced

                def case_h(t, *, override=override, forced=forced, length=length,
                           orient=orient, bot=bot, area=junc.body_area_m2):
                    if override is not None:
                        return override
                    if (
                        temp_dep_conv
                        or (has_forced_mode and not forced)
                        or forced_flow_len_m is not None
                    ):
                        rise = t - amb
                        natural = conv_fn(rise, length, orient, ambient_temp_c=amb)
                        if forced and forced_flow_len_m is not None:
                            h_forced = pcb_forced_convection_h(
                                mats.airflow_m_per_s or 0.0,
                                math.sqrt(area),
                                ambient_temp_c=amb,
                                temp_rise_c=rise,
                            )
                            return _blend_mixed_convection_h(h_forced, natural)
                        return natural
                    return mats.h_conv_bottom_w_per_m2k if bot else mats.h_conv_top_w_per_m2k

                r_film_area = 0.0 if has_ctop else (theta * junc.body_area_m2)
                ks, kt, q_out, _, _, _ = film(
                    rises[idx],
                    junc.body_area_m2,
                    r_film_area,
                    case_h,
                    emissivity=junc.case_emissivity,
                )
                gs = float(ks) * junc.body_area_m2
                gt = float(kt) * junc.body_area_m2
                q_pkg = float(q_out)
            else:
                gs = gt = q_pkg = 0.
            packages[k] = gs
            pkg_heat[k] = q_pkg
            sec[idx] += gs
            jac[idx] += gt
            q_b[idx] += q_pkg

        solid_conv_w = 0.0
        solid_rad_w = 0.0
        n_solids = len(self.solid_meshes)
        per_solid_conv = np.zeros(n_solids, dtype=np.float64)
        per_solid_rad = np.zeros(n_solids, dtype=np.float64)
        if self.solid_ext_nodes.size:
            u_s = rises[self.solid_ext_nodes]
            area_s = self.solid_ext_area_m2
            r_s = self.solid_ext_r_half
            eps_sig_s = (
                self.solid_ext_emissivity * STEFAN_BOLTZMANN
                if mats.include_radiation
                else np.zeros_like(area_s)
            )
            h_ov_s = self.solid_ext_h_override
            has_ov = np.isfinite(h_ov_s)

            def _solid_hc(t_surf: np.ndarray) -> np.ndarray:
                hc_out = np.empty_like(t_surf)
                if np.any(has_ov):
                    hc_out[has_ov] = h_ov_s[has_ov]
                if not np.all(has_ov):
                    no_ov = ~has_ov
                    for o_code, is_top_face, orient_str in (
                        (FACE_ORIENT_UP, True, top_orient),
                        (FACE_ORIENT_DOWN, False, bot_orient),
                        (2, True, "vertical"),
                    ):
                        m_o = no_ov & (self.solid_ext_orient == o_code)
                        if not np.any(m_o):
                            continue
                        if o_code == 2 and temp_dep_conv:
                            hc_out[m_o] = conv_fn(
                                t_surf[m_o] - amb,
                                conv_len_m,
                                orient_str,
                                ambient_temp_c=amb,
                            )
                        else:
                            hc_out[m_o] = _eval_face_h_conv(t_surf[m_o], is_top_face)
                return hc_out

            # Vectorized surface film balance for all exposed 3D voxel faces.
            surf_s = u_s.copy()
            lo_s = np.minimum(np.minimum(0.0, d_rad), surf_s)
            hi_s = np.maximum(np.maximum(0.0, d_rad), surf_s)
            has_r_s = np.any(r_s > 0.0)
            for _ in range(60):
                hc_s = _solid_hc(surf_s + amb)
                ts_s = ta + surf_s
                hr_s = eps_sig_s * (ts_s + t_rad_k) * (ts_s * ts_s + t_rad_k * t_rad_k)
                slope_s = hc_s + 4.0 * eps_sig_s * (ts_s ** 3)
                if not has_r_s:
                    break
                err_s = surf_s + r_s * (hc_s * surf_s + hr_s * (surf_s - d_rad)) - u_s
                ok_s = np.abs(err_s) <= 2.0e-12 * (1.0 + np.abs(u_s) + abs(d_rad))
                if np.all(ok_s):
                    break
                lo_s = np.where(err_s < 0.0, surf_s, lo_s)
                hi_s = np.where(err_s > 0.0, surf_s, hi_s)
                step_s = surf_s - err_s / (1.0 + r_s * slope_s)
                surf_s = np.where(
                    ok_s,
                    surf_s,
                    np.where((step_s >= lo_s) & (step_s <= hi_s), step_s, 0.5 * (lo_s + hi_s)),
                )
            else:
                raise RuntimeError("3D solid surface film balance did not converge")
            sec_s = (hc_s + hr_s) / (1.0 + r_s * (hc_s + hr_s))
            tan_s = slope_s / (1.0 + r_s * slope_s)
            np.add.at(sec, self.solid_ext_nodes, sec_s * area_s)
            np.add.at(jac, self.solid_ext_nodes, tan_s * area_s)
            q_conv_f = hc_s * surf_s * area_s
            q_rad_f = hr_s * (surf_s - d_rad) * area_s
            q_tot_f = q_conv_f + q_rad_f
            np.add.at(q_b, self.solid_ext_nodes, q_tot_f)
            solid_conv_w = float(np.sum(q_conv_f))
            solid_rad_w = float(np.sum(q_rad_f))
            np.add.at(per_solid_conv, self.solid_ext_solid_idx, q_conv_f)
            np.add.at(per_solid_rad, self.solid_ext_solid_idx, q_rad_f)
        solid_ext_w = 0.0
        solid_ext_rad_w = 0.0
        solid_ext_by_spec: dict[int, float] = {}
        vnet = self.voxel_network
        if vnet is not None and vnet.ext_nodes.size > 0:
            orient_names = ("horizontal_up", "horizontal_down", "vertical")
            for o_code, o_name in enumerate(orient_names):
                omask = vnet.ext_orient == o_code
                if not np.any(omask):
                    continue
                enodes = vnet.ext_nodes[omask]
                eareas = vnet.ext_area_m2[omask]
                ehres = vnet.ext_half_res_m2k_per_w[omask]
                eemis = vnet.ext_emissivity[omask]
                especs = vnet.ext_spec_idx[omask]
                u_v = rises[enodes]
                is_bot_face = o_code == 1
                eps_sig_v = (
                    eemis * STEFAN_BOLTZMANN
                    if mats.include_radiation
                    else np.zeros_like(eareas)
                )

                def _voxel_hc(
                    t_surf: np.ndarray,
                    *,
                    _o_code: int = o_code,
                    _o_name: str = o_name,
                    _is_bot: bool = is_bot_face,
                ) -> np.ndarray:
                    if _o_code == 2 and temp_dep_conv:
                        h_eval = conv_fn(t_surf - amb, conv_len_m, _o_name, ambient_temp_c=amb)
                    else:
                        h_eval = _eval_face_h_conv(t_surf, not _is_bot)
                    return (
                        np.full_like(t_surf, float(h_eval))
                        if np.isscalar(h_eval)
                        else np.asarray(h_eval, dtype=np.float64)
                    )

                # Vectorized half-voxel surface film balance matching film().
                surf_v = u_v.copy()
                lo_v = np.minimum(np.minimum(0.0, d_rad), surf_v)
                hi_v = np.maximum(np.maximum(0.0, d_rad), surf_v)
                has_r_v = np.any(ehres > 0.0)
                for _ in range(60):
                    hc_v = _voxel_hc(surf_v + amb)
                    ts_v = ta + surf_v
                    hr_v = eps_sig_v * (ts_v + t_rad_k) * (ts_v * ts_v + t_rad_k * t_rad_k)
                    slope_v = hc_v + 4.0 * eps_sig_v * (ts_v ** 3)
                    if not has_r_v:
                        break
                    err_v = surf_v + ehres * (hc_v * surf_v + hr_v * (surf_v - d_rad)) - u_v
                    ok_v = np.abs(err_v) <= 2.0e-12 * (1.0 + np.abs(u_v) + abs(d_rad))
                    if np.all(ok_v):
                        break
                    lo_v = np.where(err_v < 0.0, surf_v, lo_v)
                    hi_v = np.where(err_v > 0.0, surf_v, hi_v)
                    step_v = surf_v - err_v / (1.0 + ehres * slope_v)
                    surf_v = np.where(
                        ok_v,
                        surf_v,
                        np.where((step_v >= lo_v) & (step_v <= hi_v), step_v, 0.5 * (lo_v + hi_v)),
                    )
                else:
                    raise RuntimeError("3D voxel surface film balance did not converge")

                ks_v = (hc_v + hr_v) / (1.0 + ehres * (hc_v + hr_v))
                kt_v = slope_v / (1.0 + ehres * slope_v)
                q_conv_v = hc_v * surf_v * eareas
                q_rad_v = hr_v * (surf_v - d_rad) * eareas
                q_tot_v = q_conv_v + q_rad_v

                np.add.at(sec, enodes, ks_v * eareas)
                np.add.at(jac, enodes, kt_v * eareas)
                np.add.at(q_b, enodes, q_tot_v)
                solid_ext_w += float(np.sum(q_tot_v))
                solid_ext_rad_w += float(np.sum(q_rad_v))
                for sid in np.unique(especs):
                    sid_i = int(sid)
                    solid_ext_by_spec[sid_i] = solid_ext_by_spec.get(sid_i, 0.0) + float(
                        np.sum(q_tot_v[especs == sid])
                    )

        return (
            sec, jac, q_b, face_conv_w, rad_w, edge_w, packages, pkg_heat, h_face, foot,
            solid_conv_w, solid_rad_w, per_solid_conv, per_solid_rad,
            solid_ext_w, solid_ext_rad_w, solid_ext_by_spec,
        )

    static_diag = self.base_diag.copy()
    if self.board_sink_diag is not None:
        static_diag += self.board_sink_diag
    if self.solid_fixed_nodes.size:
        np.add.at(static_diag, self.solid_fixed_nodes, self.solid_fixed_g)
    if self.chassis_diag is not None:
        static_diag += self.chassis_diag
    if _cap_over_dt is not None:
        static_diag += _cap_over_dt
    rhs_eff = rhs.copy()
    if self.board_sink_rhs is not None:
        rhs_eff += self.board_sink_rhs
    if self.chassis_rhs is not None:
        rhs_eff += self.chassis_rhs
    # Evaluate the new physical boundary only once per accepted step.
    data = boundary(delta_t_flat)
    boundary_ok = False
    for rad_step in range(1, n_rad_loops + 1):
        check_solver_cancelled()
        rad_iters = rad_step
        sec, jac, q_b = data[:3]
        diag = static_diag + jac
        tangent_rhs = rhs_eff + jac * delta_t_flat - q_b

        if len(self._csr_diag_slots) == self.n_total:
            csr_data = self._base_csr_data.copy()
            csr_data[self._csr_diag_slots] = diag + self._off_diag_contrib
            mat_csr = csr_matrix(
                (csr_data, self._csr_indices, self._csr_indptr),
                shape=(self.n_total, self.n_total),
                copy=False,
            )
        else:
            mat_csr = coo_matrix(
                (np.concatenate([diag, self.off_vals]),
                 (np.concatenate([self.diag_idx, self.off_rows]),
                  np.concatenate([self.diag_idx, self.off_cols]))),
                shape=(self.n_total, self.n_total),
            ).tocsr()

        x0_vec = delta_t_flat
        free = ~fixed if clamp_ids else slice(None)
        matrix = mat_csr[free][:, free] if clamp_ids else mat_csr
        reduced_rhs = (tangent_rhs - mat_csr @ target)[free] if clamp_ids else tangent_rhs
        x0_arg = (
            None
            if (
                rad_step == 1
                and not clamp_ids
                and self._has_board_device_heat
                and not np.any(x0_vec)
            )
            else x0_vec[free]
        )
        step_rtol: float | None = None
        if (
            nonlinear_bc
            and self.n_total >= 40_000
            and (not warm_started or projected or large_steady)
            # On subsequent electrical updates only losses change. A
            # loose first solve would force extra boundary iterations
            # even when the previous solution already meets tolerance.
            and not _feedback_update
            and rad_step < n_rad_loops
            and _cap_over_dt is None
        ):
            if rad_step == 1:
                step_rtol = 1.0e-5 if projected else 1.0e-4
            elif rad_step == 2:
                step_rtol = 1.0e-6 if projected else 1.0e-5
        delta_t_flat, solver_used, residual_norm = self._solve_spd(
            matrix,
            reduced_rhs,
            x0=x0_arg,
            rtol_override=step_rtol,
        )
        last_used_rtol = (
            float(step_rtol) if step_rtol is not None else float(self._spd_solver.rtol)
        )
        if clamp_ids:
            full = target.copy()
            full[free] = delta_t_flat
            delta_t_flat = full
        # Backtrack the physical residual (including the refreshed convection film).
        # Fixed clamp temperatures are imposed exactly, never under-relaxed.
        step_vec = delta_t_flat - x0_vec
        previous = np.linalg.norm((tangent_rhs - mat_csr @ x0_vec)[free])
        relax = 1.0
        for _ in range(35):
            candidate = x0_vec + relax * step_vec
            if clamp_ids:
                candidate[fixed] = target[fixed]
            if np.all(candidate > -ta):
                data = boundary(candidate)
                phys_res = rhs_eff - mat_csr @ candidate + jac * candidate - data[2]
                if (not nonlinear_bc or np.linalg.norm(phys_res[free]) <=
                        previous*(1-1e-4*relax) + max(1e-12, 1e-9*np.linalg.norm(rhs_eff))):
                    break
            relax *= .5
        else:
            # Never report a rejected iterate as converged.
            candidate = x0_vec
            data = boundary(candidate)
            delta_t_flat = candidate
            max_diff = math.inf
            break
        delta_t_flat = candidate
        max_diff = float(np.max(np.abs(candidate-x0_vec)))
        # Nonlinear balance cannot be resolved below the tolerance of the
        # final linear solve (large meshes may use iterative PCG).
        flux_tol = max(5e-11, 1e-10 * np.linalg.norm(rhs_eff),
                       self._spd_solver.rtol * np.linalg.norm(reduced_rhs))
        if not nonlinear_bc or (
            max_diff <= rad_tol_c
            and np.max(np.abs(phys_res[free]), initial=0.) <= flux_tol
            and last_used_rtol <= self._spd_solver.rtol
        ):
            boundary_ok = True
            break

    (
        sec_final,
        _,
        q_b_final,
        face_convection_heat_w,
        face_radiation_heat_w,
        edge_heat_w,
        g_top_solved,
        pkg_heat_solved,
        hs,
        films,
        solid_conv_heat_w,
        solid_rad_heat_w,
        per_solid_conv_w,
        per_solid_rad_w,
        solid_ext_heat_w,
        solid_ext_rad_w,
        solid_ext_by_spec,
    ) = data
    return assemble_thermal_result(
        self,
        mat_csr=mat_csr,
        sec_final=sec_final,
        jac=jac,
        clamp_ids=clamp_ids,
        free=free,
        amb=amb,
        d_rad=d_rad,
        delta_t_flat=delta_t_flat,
        temp_c=temp_c,
        port_p=port_p,
        p_scale=patch_scale,
        power_map_w=power_map_w,
        joule_power_map_w=joule_power_map_w,
        n_junc=n_junc,
        total_power_w=total_power_w,
        q_b_final=q_b_final,
        face_convection_heat_w=face_convection_heat_w,
        face_radiation_heat_w=face_radiation_heat_w,
        edge_heat_w=edge_heat_w,
        pkg_heat_solved=pkg_heat_solved,
        hs=hs,
        films=films,
        solid_conv_heat_w=solid_conv_heat_w,
        solid_rad_heat_w=solid_rad_heat_w,
        per_solid_conv_w=per_solid_conv_w,
        per_solid_rad_w=per_solid_rad_w,
        solid_ext_heat_w=solid_ext_heat_w,
        solid_ext_rad_w=solid_ext_rad_w,
        solid_ext_by_spec=solid_ext_by_spec,
        rad_iters=rad_iters,
        residual_norm=residual_norm,
        solver_used=solver_used,
        boundary_ok=boundary_ok,
        top_n_hotspots=top_n_hotspots,
        _cap_over_dt=_cap_over_dt,
        _prev_delta_t=_prev_delta_t,
        rhs_eff=rhs_eff,
    )
