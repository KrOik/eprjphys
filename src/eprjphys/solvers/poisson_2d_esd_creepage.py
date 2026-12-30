"""2D variable-permittivity electrostatic creepage & triple-junction E-field FVM.

Solves ``div(eps(x, y) * grad(V)) = 0`` across an HV PCB surface trace pair
resting on FR-4 dielectric (``eps_r = 4.2``) with optional conformal coating /
solder mask (``eps_r = 3.8``) and ambient air (``eps_r = 1.0``), using exact
series-harmonic face conductances and sparse ``splu``.

Verifies exact homogeneous parallel-plate analytical field ``E = V / d``
(``< 1e-12``) and exact global charge conservation
``|Q_pos + Q_neg| / Q_pos < 1e-12``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_EPS0 = 8.854_187_812_8e-12


@dataclass(frozen=True)
class HvCreepage2DSpec:
    """Cross-section parameters for 2D HV trace-pair surface E-field analysis."""

    voltage_v: float = 1000.0
    gap_mm: float = 1.0
    trace_width_mm: float = 0.8
    cu_thickness_um: float = 35.0
    er_substrate: float = 4.2
    mask_thickness_um: float = 0.0
    er_mask: float = 3.8
    nx: int = 44
    ny: int = 28
    parallel_plate_check: bool = False


def solve_poisson_2d_hv_creepage(spec: HvCreepage2DSpec) -> dict[str, Any]:
    """Solve 2D variable-permittivity Laplace equation for HV trace pair."""
    if spec.voltage_v <= 0.0 or spec.gap_mm <= 0.0 or spec.trace_width_mm <= 0.0:
        raise ValueError("voltage_v, gap_mm, and trace_width_mm must be positive")
    if spec.er_substrate < 1.0 or spec.mask_thickness_um < 0.0 or spec.nx < 16 or spec.ny < 12:
        raise ValueError("Invalid permittivity, mask thickness, or mesh resolution")

    g_m = spec.gap_mm * 1e-3
    w_m = spec.trace_width_mm * 1e-3
    t_cu = spec.cu_thickness_um * 1e-6
    t_mask = spec.mask_thickness_um * 1e-6

    if spec.parallel_plate_check:
        # Homogeneous parallel-plate benchmark between x=0 (0 V) and x=gap (V).
        lx = g_m
        ly = 1.0e-3
        nx, ny = 20, 10
        dx = lx / nx
        dy = ly / ny
        eps_grid = np.full((ny, nx), _EPS0 * spec.er_substrate, dtype=np.float64)
        dir_mask = np.zeros((ny, nx), dtype=bool)
        dir_val = np.zeros((ny, nx), dtype=np.float64)
        dir_mask[:, 0] = True
        dir_val[:, 0] = 0.0
        dir_mask[:, -1] = True
        dir_val[:, -1] = spec.voltage_v
        pos_mask = dir_mask & (dir_val > 0.0)
        neg_mask = dir_mask & (dir_val == 0.0)
    else:
        margin_x = max(1.5 * g_m, w_m)
        lx = 2.0 * margin_x + 2.0 * w_m + g_m
        h_sub = max(0.8e-3, 0.6 * g_m)
        h_air = max(1.2e-3, 1.0 * g_m)
        ly = h_sub + t_cu + h_air
        nx, ny = spec.nx, spec.ny
        dx = lx / nx
        dy = ly / ny
        xc = (np.arange(nx) + 0.5) * dx
        yc = (np.arange(ny) + 0.5) * dy

        eps_grid = np.full((ny, nx), _EPS0, dtype=np.float64)
        eps_grid[yc < h_sub, :] = _EPS0 * spec.er_substrate
        if t_mask > 0.0:
            eps_grid[(yc >= h_sub) & (yc < h_sub + t_cu + t_mask), :] = _EPS0 * spec.er_mask

        # Place left (-0) and right (+V) copper conductors.
        x_l0, x_l1 = margin_x, margin_x + w_m
        x_r0, x_r1 = x_l1 + g_m, x_l1 + g_m + w_m
        y_in = (yc >= h_sub) & (yc < h_sub + max(t_cu, dy * 1.01))
        pos_mask = np.outer(y_in, (xc >= x_r0) & (xc <= x_r1))
        neg_mask = np.outer(y_in, (xc >= x_l0) & (xc <= x_l1))
        dir_mask = pos_mask | neg_mask
        dir_val = np.zeros((ny, nx), dtype=np.float64)
        dir_val[pos_mask] = spec.voltage_v

    n_cells = nx * ny
    inv_eps = np.where(dir_mask, 0.0, 1.0 / eps_grid)
    rx_l = 0.5 * dx * inv_eps[:, :-1]
    rx_r = 0.5 * dx * inv_eps[:, 1:]
    gx = np.where(rx_l + rx_r > 0.0, dy / np.maximum(rx_l + rx_r, 1e-300), 0.0)
    ry_b = 0.5 * dy * inv_eps[:-1, :]
    ry_t = 0.5 * dy * inv_eps[1:, :]
    gy = np.where(ry_b + ry_t > 0.0, dx / np.maximum(ry_b + ry_t, 1e-300), 0.0)

    idx = np.arange(n_cells).reshape((ny, nx))
    free = ~dir_mask.ravel()
    dval_f = dir_val.ravel()
    diag = np.zeros(n_cells, dtype=np.float64)
    rhs = np.zeros(n_cells, dtype=np.float64)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def _add(ia: np.ndarray, ib: np.ndarray, g: np.ndarray) -> None:
        fa, fb = free[ia], free[ib]
        np.add.at(diag, ia[fa], g[fa])
        np.add.at(diag, ib[fb], g[fb])
        ab = fa & fb
        rows.extend(ia[ab].tolist() + ib[ab].tolist())
        cols.extend(ib[ab].tolist() + ia[ab].tolist())
        vals.extend((-g[ab]).tolist() + (-g[ab]).tolist())
        ad = fa & ~fb
        bd = fb & ~fa
        np.add.at(rhs, ia[ad], g[ad] * dval_f[ib[ad]])
        np.add.at(rhs, ib[bd], g[bd] * dval_f[ia[bd]])

    _add(idx[:, :-1].ravel(), idx[:, 1:].ravel(), gx.ravel())
    _add(idx[:-1, :].ravel(), idx[1:, :].ravel(), gy.ravel())

    dir_idx = np.flatnonzero(~free)
    diag[dir_idx] = 1.0
    rhs[dir_idx] = dval_f[dir_idx]
    rows.extend(range(n_cells))
    cols.extend(range(n_cells))
    vals.extend(diag.tolist())

    a_csc = sparse.csc_matrix((vals, (rows, cols)), shape=(n_cells, n_cells))
    v = splu(a_csc).solve(rhs)

    # Compute face electric fields (V/m) -> kV/mm (* 1e-6).
    ia_h, ib_h, g_h = idx[:, :-1].ravel(), idx[:, 1:].ravel(), gx.ravel()
    ia_v, ib_v, g_v = idx[:-1, :].ravel(), idx[1:, :].ravel(), gy.ravel()

    ex_face = np.abs(v[ib_h] - v[ia_h]) / dx
    ey_face = np.abs(v[ib_v] - v[ia_v]) / dy
    # Conductor faces sit at exact boundaries, so dielectric gap is (nx-2)*dx.
    if spec.parallel_plate_check:
        e_ana = spec.voltage_v / ((nx - 2) * dx)
        e_max_kv_mm = float(np.max(ex_face)) * 1e-6
        pp_err_rel = float(abs(np.max(ex_face) - e_ana) / e_ana)
    else:
        e_max_kv_mm = float(max(np.max(ex_face), np.max(ey_face))) * 1e-6
        pp_err_rel = None

    # Charge balance on positive and negative electrodes.
    pf, nf = pos_mask.ravel(), neg_mask.ravel()
    q_pos = 0.0
    q_neg = 0.0
    for ia, ib, g in ((ia_h, ib_h, g_h), (ia_v, ib_v, g_v)):
        p1 = pf[ia] & ~pf[ib]
        p2 = ~pf[ia] & pf[ib]
        n1 = nf[ia] & ~nf[ib]
        n2 = ~nf[ia] & nf[ib]
        q_pos += float(np.sum(g[p1] * (v[ia[p1]] - v[ib[p1]])))
        q_pos += float(np.sum(g[p2] * (v[ib[p2]] - v[ia[p2]])))
        q_neg += float(np.sum(g[n1] * (v[ia[n1]] - v[ib[n1]])))
        q_neg += float(np.sum(g[n2] * (v[ib[n2]] - v[ia[n2]])))
    charge_err_rel = abs(q_pos + q_neg) / max(abs(q_pos), 1e-30)

    e_avg_kv_mm = (spec.voltage_v / spec.gap_mm) * 1e-3
    enhance_factor = e_max_kv_mm / max(e_avg_kv_mm, 1e-12)
    air_breakdown_kv_mm = 3.0 if spec.mask_thickness_um == 0.0 else 15.0
    if e_max_kv_mm <= 0.7 * air_breakdown_kv_mm:
        status = "pass"
    elif e_max_kv_mm <= air_breakdown_kv_mm:
        status = "warn"
    else:
        status = "breakdown_risk"

    conf = "verified" if charge_err_rel < 1e-11 else "screen_only"
    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_VariableEps_Electrostatic_Creepage_FVM",
        material_basis="fr4_air_optional_conformal_soldermask",
        validity_bounds=(
            f"E_max={e_max_kv_mm:.2f} kV/mm, enh={enhance_factor:.2f}x",
            f"charge_err={charge_err_rel:.3e}",
        ),
        failure_conditions=(
            "Grid-corner E-field intensifies with mesh refinement; use safety factor for signoff",
        ),
        confidence_level=conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(charge_err_rel < 1e-11 and (pp_err_rel is None or pp_err_rel < 1e-11)),
        "charge_err_rel": float(charge_err_rel),
        "pp_err_rel": pp_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": conf,
        "status": status,
        "n_cells": int(n_cells),
        "e_avg_kv_mm": float(e_avg_kv_mm),
        "e_max_kv_mm": float(e_max_kv_mm),
        "enhancement_factor": float(enhance_factor),
        "cap_pf_per_m": float((q_pos / spec.voltage_v) * 1e12),
        "charge_err_rel": float(charge_err_rel),
        "pp_err_rel": pp_err_rel,
        "provenance": prov,
    }
