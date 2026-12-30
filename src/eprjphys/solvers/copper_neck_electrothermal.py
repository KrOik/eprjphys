"""Nonlinear 2D electro-thermal FVM solver for PCB copper necks, bends, notches, and pulses.

Couples steady or transient 2D electrical conduction -div(t * sigma(T) * grad V) = 0 with
2D thermal conduction + convection/radiation (rho*cp*t*dT/dt - div(t * k(T) * grad T) +
h_tot*(T - T_amb) = q''). Splits each edge Joule dissipation 0.5 * G_e * (V_u - V_v)^2
equally onto its two incident cells for exact discrete energy conservation (< 1e-13).
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    ConservationAudit,
    PhysicsProvenance,
    copper_resistivity,
    copper_thermal_conductivity,
    copper_volumetric_heat_capacity,
    validate_positive_finite,
)
from eprjphys.solvers.thermal_25d import linearized_radiation_h


def make_neck_geometry(
    length_mm: float = 10.0,
    wide_mm: float = 3.0,
    neck_length_mm: float = 2.0,
    neck_width_mm: float = 0.6,
    dx_mm: float = 0.1,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Build a symmetric stepped copper neck mask with left source and right sink strips."""
    nx = max(6, int(round(length_mm / dx_mm)))
    ny = max(6, int(round(wide_mm / dx_mm)))
    dx = length_mm / nx
    dy = wide_mm / ny
    xc = (np.arange(nx) + 0.5) * dx - 0.5 * length_mm
    yc = (np.arange(ny) + 0.5) * dy - 0.5 * wide_mm
    mask = np.ones((ny, nx), dtype=bool)
    in_neck_x = np.abs(xc) <= 0.5 * neck_length_mm
    out_neck_y = np.abs(yc) > 0.5 * neck_width_mm
    mask[np.ix_(out_neck_y, in_neck_x)] = False
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, 0] = mask[:, 0]
    snk[:, -1] = mask[:, -1]
    return mask, src, snk, dx, dy


def make_l_bend_geometry(
    arm_mm: float = 4.0,
    width_mm: float = 1.2,
    miter_fraction: float = 0.0,
    dx_mm: float = 0.1,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Build a 90-degree L-bend copper mask with optional 45-degree outer corner miter."""
    if not (0.0 <= miter_fraction <= 0.85):
        raise ValueError("miter_fraction must be in [0.0, 0.85]")
    n = max(8, int(round(arm_mm / dx_mm)))
    d = arm_mm / n
    xc = (np.arange(n) + 0.5) * d
    yc = (np.arange(n) + 0.5) * d
    xx, yy = np.meshgrid(xc, yc)
    # Horizontal arm along bottom (y <= width) + vertical arm along left (x <= width).
    mask = (yy <= width_mm) | (xx <= width_mm)
    if miter_fraction > 0.0:
        cut = miter_fraction * width_mm
        # Cut outer corner near (0, 0): remove x + y < cut.
        mask = mask & ((xx + yy) >= cut)
    src = np.zeros_like(mask)
    snk = np.zeros_like(mask)
    src[:, -1] = mask[:, -1]
    snk[-1, :] = mask[-1, :]
    return mask, src, snk, d, d


def _build_active_edges(
    mask: np.ndarray,
    dx_m: float,
    dy_m: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]:
    """Return active-cell index map and undirected neighbor edges with geometric factors."""
    ny, nx = mask.shape
    active_ids = np.full((ny, nx), -1, dtype=np.int64)
    n_act = int(np.sum(mask))
    if n_act < 2:
        raise ValueError("mask must contain at least 2 active copper cells")
    active_ids[mask] = np.arange(n_act, dtype=np.int64)

    # Horizontal edges: flux area = dy, distance = dx -> geom = dy / dx.
    hx = mask[:, :-1] & mask[:, 1:]
    hu = active_ids[:, :-1][hx]
    hv = active_ids[:, 1:][hx]
    hg = np.full(hu.size, dy_m / dx_m, dtype=float)

    # Vertical edges: flux area = dx, distance = dy -> geom = dx / dy.
    vy = mask[:-1, :] & mask[1:, :]
    vu = active_ids[:-1, :][vy]
    vv = active_ids[1:, :][vy]
    vg = np.full(vu.size, dx_m / dy_m, dtype=float)

    eu = np.concatenate((hu, vu))
    ev = np.concatenate((hv, vv))
    geom = np.concatenate((hg, vg))
    return active_ids, eu, ev, geom, np.nonzero(mask)[0], n_act


def _assemble_laplacian(
    n_act: int,
    eu: np.ndarray,
    ev: np.ndarray,
    edge_g: np.ndarray,
) -> Any:
    diag = np.zeros(n_act, dtype=float)
    np.add.at(diag, eu, edge_g)
    np.add.at(diag, ev, edge_g)
    idx = np.arange(n_act, dtype=np.int64)
    return coo_matrix(
        (
            np.concatenate((-edge_g, -edge_g, diag)),
            (
                np.concatenate((eu, ev, idx)),
                np.concatenate((ev, eu, idx)),
            ),
        ),
        shape=(n_act, n_act),
    ).tocsc()


def _solve_electric(
    n_act: int,
    eu: np.ndarray,
    ev: np.ndarray,
    geom: np.ndarray,
    sigma_cell: np.ndarray,
    t_m: float,
    src_nodes: np.ndarray,
    snk_nodes: np.ndarray,
    *,
    voltage_v: float | None,
    current_a: float | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, float, float, float, float]:
    """Solve electrical conduction and return (V, p_cell, edge_g, I, V_span, kcl_rel, e_rel)."""
    su, sv = sigma_cell[eu], sigma_cell[ev]
    edge_g = t_m * geom * (2.0 * su * sv) / np.maximum(su + sv, 1.0e-30)

    is_fixed = np.zeros(n_act, dtype=bool)
    is_fixed[src_nodes] = True
    is_fixed[snk_nodes] = True
    free = np.flatnonzero(~is_fixed)

    # Solve with unit voltage (V_src = 1, V_snk = 0) when current_a is given, then scale.
    v_apply = 1.0 if voltage_v is None else float(voltage_v)
    v_sol = np.zeros(n_act, dtype=float)
    v_sol[src_nodes] = v_apply
    v_sol[snk_nodes] = 0.0

    lap = _assemble_laplacian(n_act, eu, ev, edge_g).tocsr()
    if free.size > 0:
        rhs = -(lap[free][:, src_nodes] @ v_sol[src_nodes])
        v_sol[free] = splu(lap[free][:, free].tocsc()).solve(rhs)

    i_node = lap @ v_sol
    i_src = float(np.sum(i_node[src_nodes]))
    i_snk = float(np.sum(i_node[snk_nodes]))
    if current_a is not None:
        scale = float(current_a) / max(i_src, 1.0e-30)
        v_sol *= scale
        i_node *= scale
        i_src *= scale
        i_snk *= scale
        v_span = v_apply * scale
    else:
        v_span = v_apply

    # Exact edge-split Joule dissipation guarantees sum(p_cell) == I * V_span identically.
    dv_edge = v_sol[eu] - v_sol[ev]
    p_edge = edge_g * (dv_edge * dv_edge)
    p_cell = np.zeros(n_act, dtype=float)
    np.add.at(p_cell, eu, 0.5 * p_edge)
    np.add.at(p_cell, ev, 0.5 * p_edge)

    p_tot = float(np.sum(p_cell))
    p_port = float(i_src * v_span)
    kcl_rel = abs(i_src + i_snk) / max(abs(i_src), 1.0e-30)
    e_rel = abs(p_tot - p_port) / max(abs(p_port), 1.0e-30)
    return v_sol, p_cell, edge_g, i_src, v_span, kcl_rel, e_rel


def _compute_j_mag(
    active_ids: np.ndarray,
    v_sol: np.ndarray,
    sigma_cell: np.ndarray,
    dx_m: float,
    dy_m: float,
) -> np.ndarray:
    """Compute cell-centered |J| (A/mm^2) from active neighbor voltage differences."""
    ny, nx = active_ids.shape
    v_grid = np.full((ny, nx), np.nan, dtype=float)
    valid = active_ids >= 0
    v_grid[valid] = v_sol[active_ids[valid]]

    dv_dx = np.zeros((ny, nx), dtype=float)
    dv_dy = np.zeros((ny, nx), dtype=float)
    for r in range(ny):
        for c in range(nx):
            if not valid[r, c]:
                continue
            v0 = v_grid[r, c]
            has_l = c > 0 and valid[r, c - 1]
            has_r = c + 1 < nx and valid[r, c + 1]
            if has_l and has_r:
                dv_dx[r, c] = (v_grid[r, c + 1] - v_grid[r, c - 1]) / (2.0 * dx_m)
            elif has_r:
                dv_dx[r, c] = (v_grid[r, c + 1] - v0) / dx_m
            elif has_l:
                dv_dx[r, c] = (v0 - v_grid[r, c - 1]) / dx_m

            has_d = r > 0 and valid[r - 1, c]
            has_u = r + 1 < ny and valid[r + 1, c]
            if has_d and has_u:
                dv_dy[r, c] = (v_grid[r + 1, c] - v_grid[r - 1, c]) / (2.0 * dy_m)
            elif has_u:
                dv_dy[r, c] = (v_grid[r + 1, c] - v0) / dy_m
            elif has_d:
                dv_dy[r, c] = (v0 - v_grid[r - 1, c]) / dy_m

    e_mag = np.hypot(dv_dx[valid], dv_dy[valid])
    j_a_mm2 = (sigma_cell * e_mag) * 1.0e-6
    return j_a_mm2


def solve_copper_neck_steady(
    mask: np.ndarray,
    source_mask: np.ndarray,
    sink_mask: np.ndarray,
    *,
    dx_mm: float,
    dy_mm: float,
    thickness_mm: float = 0.035,
    current_a: float | None = None,
    voltage_v: float | None = None,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    include_radiation: bool = False,
    emissivity: float = 0.85,
    clamp_terminals_to_ambient: bool = False,
    constant_rho_ohm_m: float | None = None,
    constant_k_w_mk: float | None = None,
    max_iter: int = 30,
    tol_c: float = 1.0e-3,
) -> dict[str, Any]:
    """Steady-state coupled 2D electro-thermal FVM on an arbitrary PCB copper shape."""
    if (current_a is None) == (voltage_v is None):
        raise ValueError("Specify exactly one of current_a or voltage_v")
    if current_a is not None:
        validate_positive_finite(current_a, "current_a")
    if voltage_v is not None:
        validate_positive_finite(voltage_v, "voltage_v")
    dx_m = validate_positive_finite(dx_mm, "dx_mm") * 1.0e-3
    dy_m = validate_positive_finite(dy_mm, "dy_mm") * 1.0e-3
    t_m = validate_positive_finite(thickness_mm, "thickness_mm") * 1.0e-3
    if h_top_w_m2k < 0.0 or h_bot_w_m2k < 0.0:
        raise ValueError("Convection coefficients must be >= 0")

    cu = np.asarray(mask, dtype=bool)
    src_m = np.asarray(source_mask, dtype=bool) & cu
    snk_m = np.asarray(sink_mask, dtype=bool) & cu
    if cu.ndim != 2 or src_m.shape != cu.shape or snk_m.shape != cu.shape:
        raise ValueError("mask, source_mask, sink_mask must be matching 2D boolean arrays")
    if not np.any(src_m) or not np.any(snk_m) or np.any(src_m & snk_m):
        raise ValueError("source_mask and sink_mask must be non-empty disjoint subsets of mask")
    if (
        not clamp_terminals_to_ambient
        and (h_top_w_m2k + h_bot_w_m2k <= 0.0)
        and not include_radiation
    ):
        raise ValueError("Thermal problem requires convection/radiation or clamped terminals")

    active_ids, eu, ev, geom, _, n_act = _build_active_edges(cu, dx_m, dy_m)
    src_nodes = active_ids[src_m]
    snk_nodes = active_ids[snk_m]
    cell_area = dx_m * dy_m

    temps_c = np.full(n_act, float(ambient_c), dtype=float)
    const_mode = constant_rho_ohm_m is not None and constant_k_w_mk is not None
    converged = False
    iters = 0
    v_sol = np.zeros(n_act, dtype=float)
    p_cell = np.zeros(n_act, dtype=float)
    i_tot = 0.0
    v_span = 0.0
    kcl_rel = 0.0
    e_rel = 0.0
    th_bal_rel = 0.0
    sigma_cell = np.ones(n_act, dtype=float)

    th_fixed = np.zeros(n_act, dtype=bool)
    if clamp_terminals_to_ambient:
        th_fixed[src_nodes] = True
        th_fixed[snk_nodes] = True
    th_free = np.flatnonzero(~th_fixed)

    for it in range(1, max_iter + 1):
        iters = it
        if constant_rho_ohm_m is not None:
            sigma_cell = np.full(n_act, 1.0 / float(constant_rho_ohm_m), dtype=float)
        else:
            sigma_cell = np.array(
                [1.0 / copper_resistivity(float(tc)) for tc in temps_c], dtype=float
            )
        v_sol, p_cell, _eg, i_tot, v_span, kcl_rel, e_rel = _solve_electric(
            n_act,
            eu,
            ev,
            geom,
            sigma_cell,
            t_m,
            src_nodes,
            snk_nodes,
            voltage_v=voltage_v,
            current_a=current_a,
        )

        if constant_k_w_mk is not None:
            k_cell = np.full(n_act, float(constant_k_w_mk), dtype=float)
        else:
            k_cell = np.array(
                [copper_thermal_conductivity(float(tc), strict_domain=False) for tc in temps_c],
                dtype=float,
            )
        ku, kv = k_cell[eu], k_cell[ev]
        th_edge_g = t_m * geom * (2.0 * ku * kv) / np.maximum(ku + kv, 1.0e-30)
        k_lap = _assemble_laplacian(n_act, eu, ev, th_edge_g).tocsr()

        h_rad = (
            linearized_radiation_h(temps_c, ambient_c, emissivity)
            if (include_radiation and emissivity > 0.0)
            else 0.0
        )
        g_ext = (h_top_w_m2k + h_bot_w_m2k + 2.0 * h_rad) * cell_area
        if np.ndim(g_ext) == 0:
            g_ext_vec = np.full(n_act, float(g_ext), dtype=float)
        else:
            g_ext_vec = np.asarray(g_ext, dtype=float)

        a_mat = k_lap.copy()
        a_mat.setdiag(a_mat.diagonal() + g_ext_vec)
        rise = np.zeros(n_act, dtype=float)
        if th_free.size > 0:
            rise[th_free] = splu(a_mat[th_free][:, th_free].tocsc()).solve(p_cell[th_free])
        t_next = float(ambient_c) + rise
        if not const_mode and (
            float(np.max(t_next)) > CU_MAX_TEMP_C or float(np.min(t_next)) < CU_MIN_TEMP_C
        ):
            raise ValueError(
                f"Copper neck temperature {float(np.max(t_next)):.2f} C outside IEC 60028 "
                f"domain [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
            )
        dt_max = float(np.max(np.abs(t_next - temps_c)))
        temps_c = t_next
        if clamp_terminals_to_ambient:
            q_out = float(np.sum((a_mat @ rise)[th_free]))
            p_in_free = float(np.sum(p_cell[th_free]))
            th_bal_rel = abs(q_out - p_in_free) / max(p_in_free, 1.0e-18)
        else:
            q_out = float(np.sum(g_ext_vec * rise))
            p_in = float(np.sum(p_cell))
            th_bal_rel = abs(q_out - p_in) / max(p_in, 1.0e-18)
        if dt_max <= tol_c:
            converged = True
            break

    j_mag = _compute_j_mag(active_ids, v_sol, sigma_cell, dx_m, dy_m)
    peak_j = float(np.max(j_mag))
    mean_j = float(np.mean(j_mag))
    peak_t = float(np.max(temps_c))

    temp_grid = np.full(cu.shape, np.nan, dtype=float)
    temp_grid[cu] = temps_c
    j_grid = np.full(cu.shape, np.nan, dtype=float)
    j_grid[cu] = j_mag

    audit = ConservationAudit(
        checked=True,
        passed=bool(converged and kcl_rel < 1.0e-8 and e_rel < 1.0e-8 and th_bal_rel < 1.0e-6),
        kcl_rel_error=kcl_rel,
        energy_rel_error=max(e_rel, th_bal_rel),
        tolerance=1.0e-6,
        notes=(f"iterations={iters}", f"thermal_balance_rel={th_bal_rel:.3e}"),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Coupled_Laplace_Conduction_Thermal_FVM",
        material_basis="user_override" if const_mode else "nominal_assumed",
        validity_bounds=(
            f"cells={n_act}, thickness_mm={thickness_mm}, dx={dx_mm}, dy={dy_mm}",
            "Exact edge-split Joule power guarantees electrical energy conservation",
        ),
        failure_conditions=(
            "FR-4 substrate vertical spreading excluded (copper-only conservative bound)",
            "Peak temperature > 250 C exceeds IEC 60028 linear copper TCR",
        ),
        confidence_level="verified" if audit.passed else "screen_only",
        conservation=audit,
    ).to_dict()

    return {
        "n_cells": n_act,
        "resistance_ohm": float(v_span / max(i_tot, 1.0e-30)),
        "voltage_drop_v": float(v_span),
        "current_a": float(i_tot),
        "joule_power_w": float(np.sum(p_cell)),
        "ambient_c": float(ambient_c),
        "peak_temp_c": peak_t,
        "peak_delta_t_k": float(peak_t - float(ambient_c)),
        "peak_j_a_per_mm2": peak_j,
        "mean_j_a_per_mm2": mean_j,
        "crowding_ratio": float(peak_j / max(mean_j, 1.0e-18)),
        "kcl_rel_error": float(kcl_rel),
        "electrical_energy_rel": float(e_rel),
        "thermal_balance_rel": float(th_bal_rel),
        "iterations": iters,
        "converged": converged,
        "temp_c_grid": temp_grid,
        "j_mag_grid": j_grid,
        "provenance": provenance,
    }


def solve_copper_neck_pulse(
    mask: np.ndarray,
    source_mask: np.ndarray,
    sink_mask: np.ndarray,
    *,
    dx_mm: float,
    dy_mm: float,
    thickness_mm: float = 0.035,
    current_a: float,
    duration_s: float,
    n_steps: int = 20,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 0.0,
    h_bot_w_m2k: float = 0.0,
    time_scheme: Literal["crank_nicolson", "backward_euler"] = "backward_euler",
) -> dict[str, Any]:
    """Nonlinear 2D transient electro-thermal pulse solver on arbitrary copper shape."""
    validate_positive_finite(current_a, "current_a")
    validate_positive_finite(duration_s, "duration_s")
    if time_scheme not in ("crank_nicolson", "backward_euler"):
        raise ValueError("time_scheme must be 'crank_nicolson' or 'backward_euler'")
    if type(n_steps) is not int or n_steps < 2:
        raise ValueError("n_steps must be an int >= 2")

    dx_m = validate_positive_finite(dx_mm, "dx_mm") * 1.0e-3
    dy_m = validate_positive_finite(dy_mm, "dy_mm") * 1.0e-3
    t_m = validate_positive_finite(thickness_mm, "thickness_mm") * 1.0e-3
    cu = np.asarray(mask, dtype=bool)
    src_m = np.asarray(source_mask, dtype=bool) & cu
    snk_m = np.asarray(sink_mask, dtype=bool) & cu
    active_ids, eu, ev, geom, _, n_act = _build_active_edges(cu, dx_m, dy_m)
    src_nodes = active_ids[src_m]
    snk_nodes = active_ids[snk_m]

    cell_vol = dx_m * dy_m * t_m
    cell_area = dx_m * dy_m
    rcp_cu = copper_volumetric_heat_capacity(ambient_c)
    c_vec = np.full(n_act, rcp_cu * cell_vol, dtype=float)
    g_ext = np.full(n_act, (h_top_w_m2k + h_bot_w_m2k) * cell_area, dtype=float)
    dt = float(duration_s) / n_steps

    rise = np.zeros(n_act, dtype=float)
    e_in = 0.0
    e_out = 0.0
    times_s = [0.0]
    peak_temps_c = [float(ambient_c)]
    for step in range(1, n_steps + 1):
        temps_cur = float(ambient_c) + rise
        sigma_cell = np.array(
            [1.0 / copper_resistivity(float(tc)) for tc in temps_cur], dtype=float
        )
        _v, p_cell, _eg, _i, _vs, _kcl, _er = _solve_electric(
            n_act,
            eu,
            ev,
            geom,
            sigma_cell,
            t_m,
            src_nodes,
            snk_nodes,
            voltage_v=None,
            current_a=current_a,
        )
        k_cell = np.array(
            [copper_thermal_conductivity(float(tc), strict_domain=False) for tc in temps_cur],
            dtype=float,
        )
        ku, kv = k_cell[eu], k_cell[ev]
        th_edge_g = t_m * geom * (2.0 * ku * kv) / np.maximum(ku + kv, 1.0e-30)
        g_mat = _assemble_laplacian(n_act, eu, ev, th_edge_g).tolil()
        g_mat.setdiag(g_mat.diagonal() + g_ext)
        g_csc = g_mat.tocsc()
        c_diag = coo_matrix(
            (c_vec, (np.arange(n_act), np.arange(n_act))), shape=(n_act, n_act)
        ).tocsc()

        theta = 1.0 if (time_scheme == "backward_euler" or step == 1) else 0.5
        a_sys = (c_diag / dt) + theta * g_csc
        rhs = (c_vec / dt) * rise - (1.0 - theta) * (g_csc @ rise) + p_cell
        rise_new = splu(a_sys.tocsc()).solve(rhs)
        e_in += float(np.sum(p_cell)) * dt
        e_out += float(np.sum(g_ext * ((1.0 - theta) * rise + theta * rise_new))) * dt
        rise = rise_new
        times_s.append(step * dt)
        peak_temps_c.append(float(ambient_c + np.max(rise)))

    e_stored = float(np.dot(c_vec, rise))
    e_rel = abs(e_in - e_stored - e_out) / max(e_in, 1.0e-18)
    audit = ConservationAudit(
        checked=True,
        passed=bool(e_rel < 1.0e-4),
        energy_rel_error=float(e_rel),
        tolerance=1.0e-4,
        notes=(f"n_steps={n_steps}", f"scheme={time_scheme}"),
    )
    return {
        "times_s": times_s,
        "peak_temp_c_series": peak_temps_c,
        "peak_temp_c": peak_temps_c[-1],
        "peak_delta_t_k": float(peak_temps_c[-1] - float(ambient_c)),
        "energy_input_j": e_in,
        "energy_stored_j": e_stored,
        "energy_rejected_j": e_out,
        "energy_rel": float(e_rel),
        "provenance": PhysicsProvenance(
            model_basis="numerical",
            governing_equation="2D_Transient_ElectroThermal_Copper_Neck_FVM",
            material_basis="nominal_assumed",
            validity_bounds=(f"duration_s={duration_s}, n_steps={n_steps}",),
            failure_conditions=("Copper-only heat capacity (excludes FR-4 sinking)",),
            confidence_level="verified" if audit.passed else "screen_only",
            conservation=audit,
        ).to_dict(),
    }


def _summarize_neck_result(res: dict[str, Any], neck_width_mm: float) -> dict[str, Any]:
    """Return a compact JSON-serializable summary without 2D field arrays."""
    return {
        "neck_width_mm": float(neck_width_mm),
        "n_cells": int(res["n_cells"]),
        "resistance_ohm": float(res["resistance_ohm"]),
        "voltage_drop_v": float(res["voltage_drop_v"]),
        "current_a": float(res["current_a"]),
        "joule_power_w": float(res["joule_power_w"]),
        "peak_temp_c": float(res["peak_temp_c"]),
        "peak_delta_t_k": float(res["peak_delta_t_k"]),
        "peak_j_a_per_mm2": float(res["peak_j_a_per_mm2"]),
        "mean_j_a_per_mm2": float(res["mean_j_a_per_mm2"]),
        "crowding_ratio": float(res["crowding_ratio"]),
        "kcl_rel_error": float(res["kcl_rel_error"]),
        "electrical_energy_rel": float(res["electrical_energy_rel"]),
        "thermal_balance_rel": float(res["thermal_balance_rel"]),
        "converged": bool(res["converged"]),
    }


def _build_candidate_widths(
    neck_width_mm: float, wide_mm: float, n_candidates: int = 6
) -> list[float]:
    if abs(wide_mm - neck_width_mm) < 1.0e-9:
        return [float(neck_width_mm)]
    vals = np.linspace(neck_width_mm, wide_mm, max(2, int(n_candidates)))
    out: list[float] = []
    for v in vals:
        fv = round(float(v), 5)
        if not out or fv > out[-1] + 1.0e-7:
            out.append(fv)
    return out


def evaluate_copper_neck_repair(
    neck_width_mm: float,
    wide_mm: float,
    *,
    neck_length_mm: float = 2.0,
    total_length_mm: float = 10.0,
    thickness_mm: float = 0.035,
    current_a: float = 2.0,
    max_temp_c: float = 105.0,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    dx_mm: float = 0.1,
    n_candidates: int = 6,
    pulse_duration_s: float | None = None,
    pulse_current_a: float | None = None,
) -> dict[str, Any]:
    """Sweep widened neck geometries and recommend the minimum compliant copper width.

    Handles baselines that exceed the IEC 60028 250 C domain without aborting so wider
    repair candidates are still quantified. Returns compact JSON-safe metrics.
    """
    w_neck = validate_positive_finite(neck_width_mm, "neck_width_mm")
    w_wide = validate_positive_finite(wide_mm, "wide_mm")
    if w_wide < w_neck - 1.0e-12:
        raise ValueError("wide_mm must be >= neck_width_mm")
    w_wide = max(w_wide, w_neck)
    len_neck = validate_positive_finite(neck_length_mm, "neck_length_mm")
    len_tot = validate_positive_finite(total_length_mm, "total_length_mm")
    if len_tot <= len_neck:
        len_tot = max(len_tot, len_neck + 2.0)
    t_mm = validate_positive_finite(thickness_mm, "thickness_mm")
    i_a = validate_positive_finite(current_a, "current_a")
    if max_temp_c <= ambient_c:
        raise ValueError("max_temp_c must be > ambient_c")
    dx_req = validate_positive_finite(dx_mm, "dx_mm")
    # Keep grid size bounded for interactive study runtime on wide buses.
    eff_dx = max(dx_req, w_wide / 36.0, len_tot / 120.0)
    # Ensure at least ~2 cells across the narrowest neck.
    eff_dx = min(eff_dx, max(0.02, w_neck / 2.5))
    # Cap worst-case cell count softly via floor on eff_dx.
    max_cells_est = (len_tot / eff_dx) * (w_wide / eff_dx)
    if max_cells_est > 6000.0:
        eff_dx *= (max_cells_est / 6000.0) ** 0.5

    candidates = _build_candidate_widths(w_neck, w_wide, n_candidates=n_candidates)
    sweep: list[dict[str, Any]] = []
    baseline_over_iec_limit = False
    baseline_error: str | None = None
    recommended_summary: dict[str, Any] | None = None
    baseline_summary: dict[str, Any] | None = None

    for idx, cand_w in enumerate(candidates):
        mask, src, snk, dx_u, dy_u = make_neck_geometry(
            length_mm=len_tot,
            wide_mm=w_wide,
            neck_length_mm=len_neck,
            neck_width_mm=cand_w,
            dx_mm=eff_dx,
        )
        try:
            res = solve_copper_neck_steady(
                mask,
                src,
                snk,
                dx_mm=dx_u,
                dy_mm=dy_u,
                thickness_mm=t_mm,
                current_a=i_a,
                ambient_c=ambient_c,
                h_top_w_m2k=h_top_w_m2k,
                h_bot_w_m2k=h_bot_w_m2k,
            )
            entry = _summarize_neck_result(res, cand_w)
            entry["over_iec_limit"] = False
            entry["compliant"] = bool(entry["peak_temp_c"] <= max_temp_c)
        except ValueError as exc:
            msg = str(exc)
            if "IEC 60028" not in msg:
                raise
            entry = {
                "neck_width_mm": float(cand_w),
                "over_iec_limit": True,
                "compliant": False,
                "error": msg,
            }
            if idx == 0:
                baseline_over_iec_limit = True
                baseline_error = msg
        sweep.append(entry)
        if idx == 0:
            baseline_summary = entry
        if recommended_summary is None and entry.get("compliant") is True:
            recommended_summary = entry

    compliant_before = bool(baseline_summary and baseline_summary.get("compliant") is True)
    compliant_after = recommended_summary is not None
    rec_w = (
        float(recommended_summary["neck_width_mm"])
        if recommended_summary is not None
        else None
    )

    dt_reduction_k: float | None = None
    r_reduction_pct: float | None = None
    crowd_before: float | None = None
    crowd_after: float | None = None
    if baseline_summary and not baseline_summary.get("over_iec_limit"):
        crowd_before = float(baseline_summary["crowding_ratio"])
        if recommended_summary is not None:
            dt_reduction_k = float(
                baseline_summary["peak_temp_c"] - recommended_summary["peak_temp_c"]
            )
            r_base = float(baseline_summary["resistance_ohm"])
            r_rec = float(recommended_summary["resistance_ohm"])
            r_reduction_pct = (r_base - r_rec) / max(r_base, 1.0e-30) * 100.0
            crowd_after = float(recommended_summary["crowding_ratio"])
    elif recommended_summary is not None:
        crowd_after = float(recommended_summary["crowding_ratio"])

    pulse_before: dict[str, Any] | None = None
    pulse_after: dict[str, Any] | None = None
    if pulse_duration_s is not None:
        p_dur = validate_positive_finite(pulse_duration_s, "pulse_duration_s")
        p_cur = validate_positive_finite(
            i_a if pulse_current_a is None else pulse_current_a, "pulse_current_a"
        )
        m_b, s_b, k_b, dx_b, dy_b = make_neck_geometry(
            length_mm=len_tot,
            wide_mm=w_wide,
            neck_length_mm=len_neck,
            neck_width_mm=w_neck,
            dx_mm=eff_dx,
        )
        pb = solve_copper_neck_pulse(
            m_b,
            s_b,
            k_b,
            dx_mm=dx_b,
            dy_mm=dy_b,
            thickness_mm=t_mm,
            current_a=p_cur,
            duration_s=p_dur,
            ambient_c=ambient_c,
            h_top_w_m2k=h_top_w_m2k,
            h_bot_w_m2k=h_bot_w_m2k,
        )
        pulse_before = {
            "neck_width_mm": float(w_neck),
            "peak_temp_c": float(pb["peak_temp_c"]),
            "peak_delta_t_k": float(pb["peak_delta_t_k"]),
            "energy_rel": float(pb["energy_rel"]),
            "duration_s": float(p_dur),
            "current_a": float(p_cur),
        }
        target_w_after = rec_w if rec_w is not None else w_wide
        m_a, s_a, k_a, dx_a, dy_a = make_neck_geometry(
            length_mm=len_tot,
            wide_mm=w_wide,
            neck_length_mm=len_neck,
            neck_width_mm=target_w_after,
            dx_mm=eff_dx,
        )
        pa = solve_copper_neck_pulse(
            m_a,
            s_a,
            k_a,
            dx_mm=dx_a,
            dy_mm=dy_a,
            thickness_mm=t_mm,
            current_a=p_cur,
            duration_s=p_dur,
            ambient_c=ambient_c,
            h_top_w_m2k=h_top_w_m2k,
            h_bot_w_m2k=h_bot_w_m2k,
        )
        pulse_after = {
            "neck_width_mm": float(target_w_after),
            "peak_temp_c": float(pa["peak_temp_c"]),
            "peak_delta_t_k": float(pa["peak_delta_t_k"]),
            "energy_rel": float(pa["energy_rel"]),
            "duration_s": float(p_dur),
            "current_a": float(p_cur),
        }

    confidence = "verified" if (
        baseline_summary is not None
        and not baseline_over_iec_limit
        and baseline_summary.get("converged")
        and baseline_summary.get("thermal_balance_rel", 1.0) < 1.0e-6
    ) else "screen_only"
    return {
        "model_basis": "numerical",
        "confidence_level": confidence,
        "passed": bool(compliant_before),
        "baseline_over_iec_limit": baseline_over_iec_limit,
        "baseline_error": baseline_error,
        "neck_width_mm": float(w_neck),
        "wide_width_mm": float(w_wide),
        "neck_length_mm": float(len_neck),
        "total_length_mm": float(len_tot),
        "thickness_mm": float(t_mm),
        "current_a": float(i_a),
        "ambient_c": float(ambient_c),
        "max_temp_c": float(max_temp_c),
        "dx_used_mm": float(eff_dx),
        "compliant_before": compliant_before,
        "compliant_after": compliant_after,
        "recommended_neck_width_mm": rec_w,
        "delta_t_reduction_k": dt_reduction_k,
        "resistance_reduction_pct": r_reduction_pct,
        "crowding_ratio_before": crowd_before,
        "crowding_ratio_after": crowd_after,
        "peak_temp_c": (
            float(baseline_summary["peak_temp_c"])
            if baseline_summary and not baseline_over_iec_limit
            else None
        ),
        "crowding_ratio": crowd_before,
        "sweep": sweep,
        "pulse_before": pulse_before,
        "pulse_after": pulse_after,
        "provenance": PhysicsProvenance(
            model_basis="numerical",
            governing_equation="2D_Coupled_ElectroThermal_Neck_Repair_Sweep_FVM",
            material_basis="nominal_assumed",
            validity_bounds=(
                f"neck={w_neck:.3f}..{w_wide:.3f} mm, t={t_mm:.4f} mm, dx={eff_dx:.4f} mm",
                "Copper-only conservative thermal bound (excludes FR-4 vertical spreading)",
            ),
            failure_conditions=(
                "Baseline copper exceeds IEC 60028 250 C domain",
                "Actual board heat spreading via planes/vias lowers temperature below 2D bound",
            ),
            confidence_level=confidence,
        ).to_dict(),
    }


def _is_power_net_name(name: str) -> bool:
    up = name.upper()
    tokens = ("VCC", "VDD", "GND", "5V", "3V3", "3.3V", "12V", "VBAT", "VBUS", "PWR", "+")
    return any(tok in up for tok in tokens)


def _lookup_copper_thickness_mm(board: Any, layer_name: str) -> tuple[float, bool]:
    stackup = getattr(board, "stackup", ()) or ()
    target = layer_name.strip().lower()
    for lay in stackup:
        kind = str(getattr(lay, "kind", "")).lower()
        name = str(getattr(lay, "name", "")).strip().lower()
        if kind == "copper" and name == target:
            t_m = float(getattr(lay, "thickness_m", 0.0) or 0.0)
            if t_m > 0.0:
                return t_m * 1.0e3, False
    for lay in stackup:
        if str(getattr(lay, "kind", "")).lower() == "copper":
            t_m = float(getattr(lay, "thickness_m", 0.0) or 0.0)
            if t_m > 0.0:
                return t_m * 1.0e3, True
    return 0.035, True


def board_copper_neck_study(
    board: Any,
    *,
    net: str | None = None,
    layer: str | None = None,
    current_a: float = 2.0,
    max_temp_c: float = 105.0,
    ambient_c: float = 25.0,
    neck_width_mm: float | None = None,
    wide_width_mm: float | None = None,
    neck_length_mm: float = 2.0,
    pulse_duration_s: float | None = None,
    pulse_current_a: float | None = None,
) -> dict[str, Any]:
    """Detect PCB trace width bottlenecks and evaluate 2D electro-thermal widening repairs."""
    traces = getattr(board, "traces", ()) or ()
    groups: dict[tuple[str, str], list[float]] = {}
    for tr in traces:
        t_net = str(getattr(tr, "net", "") or "").strip()
        t_layer = str(getattr(tr, "layer", "") or "").strip()
        t_w = float(getattr(tr, "width_mm", 0.0) or 0.0)
        if not t_net or not t_layer or t_w <= 0.0:
            continue
        if net is not None and t_net != net:
            continue
        if layer is not None and t_layer != layer:
            continue
        groups.setdefault((t_net, t_layer), []).append(t_w)

    if not groups and (neck_width_mm is None or wide_width_mm is None):
        raise ValueError(
            f"No matching traces found for net={net!r}, layer={layer!r}"
        )

    selected_net = net or ""
    selected_layer = layer or ""
    det_min_w = 0.25
    det_max_w = 0.50
    segment_count = 0
    squeeze_ratio = 1.0

    if groups:
        ranked = sorted(
            groups.items(),
            key=lambda kv: (
                1 if _is_power_net_name(kv[0][0]) else 0,
                1 if (len(kv[1]) >= 2 and max(kv[1]) > min(kv[1]) * 1.05) else 0,
                max(kv[1]) / max(min(kv[1]), 1.0e-6),
                len(kv[1]),
            ),
            reverse=True,
        )
        (selected_net, selected_layer), widths = ranked[0]
        det_min_w = min(widths)
        det_max_w = max(widths)
        segment_count = len(widths)
        squeeze_ratio = det_max_w / max(det_min_w, 1.0e-6)

    use_neck_w = float(det_min_w if neck_width_mm is None else neck_width_mm)
    use_wide_w = float(det_max_w if wide_width_mm is None else wide_width_mm)
    if use_wide_w < use_neck_w:
        use_wide_w = use_neck_w

    t_mm, thickness_assumed = _lookup_copper_thickness_mm(board, selected_layer)
    repair = evaluate_copper_neck_repair(
        use_neck_w,
        use_wide_w,
        neck_length_mm=neck_length_mm,
        total_length_mm=max(8.0, neck_length_mm * 4.0),
        thickness_mm=t_mm,
        current_a=current_a,
        max_temp_c=max_temp_c,
        ambient_c=ambient_c,
        pulse_duration_s=pulse_duration_s,
        pulse_current_a=pulse_current_a,
    )
    repair["board_name"] = str(getattr(board, "name", ""))
    repair["net"] = selected_net
    repair["layer"] = selected_layer
    repair["segment_count"] = segment_count
    repair["detected_min_width_mm"] = float(det_min_w)
    repair["detected_max_width_mm"] = float(det_max_w)
    repair["squeeze_ratio"] = float(squeeze_ratio)
    repair["thickness_assumed"] = bool(thickness_assumed)
    return repair


__all__ = [
    "board_copper_neck_study",
    "evaluate_copper_neck_repair",
    "make_l_bend_geometry",
    "make_neck_geometry",
    "solve_copper_neck_pulse",
    "solve_copper_neck_steady",
]
