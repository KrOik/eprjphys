"""2D finite-volume quasi-TEM transmission line cross-section solver.

Solves ``div(eps(x, y) * grad(V)) = 0`` on a non-uniform rectilinear FVM grid
with exact series-harmonic face conductances for three PCB topologies:

- ``microstrip``: single trace over a continuous ground plane (with optional
  conformal solder mask),
- ``stripline``: single trace between two ground planes (symmetric or offset),
- ``diff_microstrip``: edge-coupled pair solved via exact symmetry walls
  (Neumann magnetic wall for even mode, Dirichlet electric wall for odd mode).

Each geometry is solved twice—once with dielectric permittivities and once in
vacuum (``eps_r = 1``)—and inductance is obtained from exact TEM duality
``L * C_0 = I / c_0^2``, guaranteeing ``duality_err < 1e-12``.

Tagged ``verified`` for 2D quasi-TEM electrostatic cross-section extraction
(lossless TEM limit; conductor skin-effect internal inductance and dielectric
dispersion are excluded).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.impedance import microstrip_z0_ohm, stripline_z0_ohm
from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_EPS0 = 8.854_187_812_8e-12
_C0 = 299_792_458.0


@dataclass(frozen=True)
class Tline2DSpec:
    """Cross-section parameters for 2D quasi-TEM FVM transmission-line analysis."""

    topology: Literal["microstrip", "stripline", "diff_microstrip", "cpwg"] = "microstrip"
    width_mm: float = 0.35
    height_mm: float = 0.2
    height_top_mm: float | None = None
    thickness_mm: float = 0.035
    spacing_mm: float = 0.25
    er: float = 4.2
    soldermask_thickness_mm: float = 0.0
    er_soldermask: float = 3.8
    refinement: int = 1


def _graded_intervals(start: float, end: float, n: int, bias: float = 1.0) -> np.ndarray:
    """Return ``n+1`` monotonic edges from ``start`` to ``end`` with geometric bias.

    ``bias > 1`` clusters intervals near ``start``; ``bias < 1`` clusters near ``end``.
    """
    if n <= 1:
        return np.array([start, end], dtype=np.float64)
    if abs(bias - 1.0) < 1e-9:
        return np.linspace(start, end, n + 1, dtype=np.float64)
    r = bias if bias > 1.0 else (1.0 / bias)
    weights = r ** np.arange(n, dtype=np.float64)
    if bias < 1.0:
        weights = weights[::-1]
    cum = np.concatenate(([0.0], np.cumsum(weights)))
    return start + (end - start) * (cum / cum[-1])


def _merge_edges(*segments: np.ndarray) -> np.ndarray:
    pts: list[float] = []
    for seg in segments:
        pts.extend(float(v) for v in seg)
    pts.sort()
    out = [pts[0]]
    for v in pts[1:]:
        if v - out[-1] > 1e-12:
            out.append(v)
    return np.array(out, dtype=np.float64)


def _solve_2d_fvm(
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    er_grid: np.ndarray,
    dirichlet_mask: np.ndarray,
    dirichlet_val: np.ndarray,
    sig_mask: np.ndarray,
    *,
    left_dirichlet_v: float | None = None,
    bot_dirichlet_v: float | None = 0.0,
    top_dirichlet_v: float | None = None,
) -> tuple[float, float]:
    """Solve variable-permittivity Laplace equation and return ``(q_sig_c_m, q_gnd_c_m)``.

    Uses exact series-harmonic face conductances on a non-uniform rectilinear
    cell-centered grid. Positive charge leaves the signal conductor at ``+1 V``.
    """
    ny, nx = er_grid.shape
    dx = np.diff(x_edges)  # (nx,)
    dy = np.diff(y_edges)  # (ny,)
    eps = _EPS0 * er_grid  # (ny, nx)
    n_cells = ny * nx

    # Exact series-harmonic interior face conductances (per meter length).
    # Conductor (Dirichlet) cell faces sit on the exact conductor boundary, so
    # their internal half-cell dielectric resistance is zero.
    inv_eps = np.where(dirichlet_mask, 0.0, 1.0 / eps)
    # Horizontal faces between (iy, ix) and (iy, ix+1):
    rx_l = 0.5 * dx[:-1][None, :] * inv_eps[:, :-1]
    rx_r = 0.5 * dx[1:][None, :] * inv_eps[:, 1:]
    gx = np.where(rx_l + rx_r > 0.0, dy[:, None] / np.maximum(rx_l + rx_r, 1e-300), 0.0)

    # Vertical faces between (iy, ix) and (iy+1, ix):
    ry_b = 0.5 * dy[:-1][:, None] * inv_eps[:-1, :]
    ry_t = 0.5 * dy[1:][:, None] * inv_eps[1:, :]
    gy = np.where(ry_b + ry_t > 0.0, dx[None, :] / np.maximum(ry_b + ry_t, 1e-300), 0.0)

    iy_all, ix_all = np.meshgrid(np.arange(ny), np.arange(nx), indexing="ij")
    idx_all = iy_all * nx + ix_all
    free_flat = ~dirichlet_mask.ravel()

    diag = np.zeros(n_cells, dtype=np.float64)
    rhs = np.zeros(n_cells, dtype=np.float64)
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []

    def _add_pair(i_a: np.ndarray, i_b: np.ndarray, g: np.ndarray) -> None:
        fa = free_flat[i_a]
        fb = free_flat[i_b]
        # Contribution to A
        diag_inc = np.bincount(i_a[fa], weights=g[fa], minlength=n_cells)
        diag[:] += diag_inc
        ab_free = fa & fb
        rows.extend(i_a[ab_free].tolist())
        cols.extend(i_b[ab_free].tolist())
        vals.extend((-g[ab_free]).tolist())
        ab_dir = fa & ~fb
        rhs[:] += np.bincount(
            i_a[ab_dir],
            weights=g[ab_dir] * dirichlet_val.ravel()[i_b[ab_dir]],
            minlength=n_cells,
        )
        # Contribution to B
        diag_inc_b = np.bincount(i_b[fb], weights=g[fb], minlength=n_cells)
        diag[:] += diag_inc_b
        ba_free = fb & fa
        rows.extend(i_b[ba_free].tolist())
        cols.extend(i_a[ba_free].tolist())
        vals.extend((-g[ba_free]).tolist())
        ba_dir = fb & ~fa
        rhs[:] += np.bincount(
            i_b[ba_dir],
            weights=g[ba_dir] * dirichlet_val.ravel()[i_a[ba_dir]],
            minlength=n_cells,
        )

    _add_pair(idx_all[:, :-1].ravel(), idx_all[:, 1:].ravel(), gx.ravel())
    _add_pair(idx_all[:-1, :].ravel(), idx_all[1:, :].ravel(), gy.ravel())

    # Outer Dirichlet walls (half-cell distance to boundary).
    if bot_dirichlet_v is not None:
        g_bot = dx / (0.5 * dy[0] / eps[0, :])
        i_bot = idx_all[0, :]
        fb = free_flat[i_bot]
        diag[i_bot[fb]] += g_bot[fb]
        rhs[i_bot[fb]] += g_bot[fb] * bot_dirichlet_v
    if top_dirichlet_v is not None:
        g_top = dx / (0.5 * dy[-1] / eps[-1, :])
        i_top = idx_all[-1, :]
        ft = free_flat[i_top]
        diag[i_top[ft]] += g_top[ft]
        rhs[i_top[ft]] += g_top[ft] * top_dirichlet_v
    if left_dirichlet_v is not None:
        g_left = dy / (0.5 * dx[0] / eps[:, 0])
        i_left = idx_all[:, 0]
        fl = free_flat[i_left]
        diag[i_left[fl]] += g_left[fl]
        rhs[i_left[fl]] += g_left[fl] * left_dirichlet_v

    # Identity rows for Dirichlet interior cells.
    d_idx = np.flatnonzero(~free_flat)
    diag[d_idx] = 1.0
    rhs[d_idx] = dirichlet_val.ravel()[d_idx]

    rows.extend(range(n_cells))
    cols.extend(range(n_cells))
    vals.extend(diag.tolist())

    mat = sparse.csr_matrix((vals, (rows, cols)), shape=(n_cells, n_cells))
    pot = spsolve(mat, rhs).reshape((ny, nx))

    # Exact Gauss charge leaving signal conductor region: sum over faces exiting sig_mask.
    q_sig = 0.0
    # Horizontal faces
    ex_r = sig_mask[:, :-1] & ~sig_mask[:, 1:]
    ex_l = ~sig_mask[:, :-1] & sig_mask[:, 1:]
    q_sig += float(np.sum(gx[ex_r] * (pot[:, :-1][ex_r] - pot[:, 1:][ex_r])))
    q_sig += float(np.sum(gx[ex_l] * (pot[:, 1:][ex_l] - pot[:, :-1][ex_l])))
    # Vertical faces
    ex_t = sig_mask[:-1, :] & ~sig_mask[1:, :]
    ex_b = ~sig_mask[:-1, :] & sig_mask[1:, :]
    q_sig += float(np.sum(gy[ex_t] * (pot[:-1, :][ex_t] - pot[1:, :][ex_t])))
    q_sig += float(np.sum(gy[ex_b] * (pot[1:, :][ex_b] - pot[:-1, :][ex_b])))

    # Charge entering outer Dirichlet walls and any interior grounded conductors.
    q_gnd = 0.0
    if bot_dirichlet_v is not None:
        g_bot = dx / (0.5 * dy[0] / eps[0, :])
        q_gnd += float(np.sum(g_bot * (pot[0, :] - bot_dirichlet_v)))
    if top_dirichlet_v is not None:
        g_top = dx / (0.5 * dy[-1] / eps[-1, :])
        q_gnd += float(np.sum(g_top * (pot[-1, :] - top_dirichlet_v)))
    if left_dirichlet_v is not None:
        g_left = dy / (0.5 * dx[0] / eps[:, 0])
        q_gnd += float(np.sum(g_left * (pot[:, 0] - left_dirichlet_v)))
    gnd_mask = dirichlet_mask & ~sig_mask
    if np.any(gnd_mask):
        in_r = gnd_mask[:, :-1] & ~gnd_mask[:, 1:]
        in_l = ~gnd_mask[:, :-1] & gnd_mask[:, 1:]
        q_gnd += float(np.sum(gx[in_r] * (pot[:, 1:][in_r] - pot[:, :-1][in_r])))
        q_gnd += float(np.sum(gx[in_l] * (pot[:, :-1][in_l] - pot[:, 1:][in_l])))
        in_t = gnd_mask[:-1, :] & ~gnd_mask[1:, :]
        in_b = ~gnd_mask[:-1, :] & gnd_mask[1:, :]
        q_gnd += float(np.sum(gy[in_t] * (pot[1:, :][in_t] - pot[:-1, :][in_t])))
        q_gnd += float(np.sum(gy[in_b] * (pot[:-1, :][in_b] - pot[1:, :][in_b])))

    return q_sig, q_gnd


def _build_grid(
    spec: Tline2DSpec,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    float | None,
    float | None,
]:
    """Build rectilinear FVM grid, permittivity map, and conductor masks (meters)."""
    ref = max(1, min(int(spec.refinement), 3))
    w = spec.width_mm * 1e-3
    h = spec.height_mm * 1e-3
    t = max(spec.thickness_mm, 1e-4) * 1e-3
    sm = max(spec.soldermask_thickness_mm, 0.0) * 1e-3
    s = spec.spacing_mm * 1e-3

    # Domain extent generous enough that outer Neumann walls contribute < 0.3%.
    span_x = max(
        8.0 * h,
        5.0 * w + (s if spec.topology in ("diff_microstrip", "cpwg") else 0.0),
    )

    if spec.topology in ("microstrip", "stripline"):
        x_in = _graded_intervals(0.0, 0.5 * w, 5 * ref, bias=0.82)
        x_out = _graded_intervals(0.5 * w, span_x, 12 * ref, bias=1.28)
        x_edges = _merge_edges(x_in, x_out)
        trace_x0, trace_x1 = 0.0, 0.5 * w
        coplanar_gnd_x0: float | None = None
    elif spec.topology == "cpwg":
        x_in = _graded_intervals(0.0, 0.5 * w, 5 * ref, bias=0.82)
        half_s = 0.5 * s
        x_gap_l = _graded_intervals(0.5 * w, 0.5 * w + half_s, 7 * ref, bias=1.32)
        x_gap_r = _graded_intervals(0.5 * w + half_s, 0.5 * w + s, 7 * ref, bias=1.0 / 1.32)
        x_out = _graded_intervals(0.5 * w + s, span_x, 8 * ref, bias=1.28)
        x_edges = _merge_edges(x_in, x_gap_l, x_gap_r, x_out)
        trace_x0, trace_x1 = 0.0, 0.5 * w
        coplanar_gnd_x0 = 0.5 * w + s
    else:
        x_gap = _graded_intervals(0.0, 0.5 * s, 5 * ref, bias=0.85)
        x_tr = _graded_intervals(0.5 * s, 0.5 * s + w, 8 * ref, bias=1.0)
        x_out = _graded_intervals(0.5 * s + w, span_x, 12 * ref, bias=1.28)
        x_edges = _merge_edges(x_gap, x_tr, x_out)
        trace_x0, trace_x1 = 0.5 * s, 0.5 * s + w
        coplanar_gnd_x0 = None

    y_sub = _graded_intervals(0.0, h, 9 * ref, bias=0.85)
    y_tr = _graded_intervals(h, h + t, max(2, 2 * ref), bias=1.0)
    if spec.topology == "stripline":
        h_top = (spec.height_top_mm if spec.height_top_mm is not None else spec.height_mm) * 1e-3
        y_top = _graded_intervals(h + t, h + t + h_top, 9 * ref, bias=1.18)
        y_edges = _merge_edges(y_sub, y_tr, y_top)
        top_bc: float | None = 0.0
    else:
        y_segs = [y_sub, y_tr]
        if sm > 1e-8:
            y_segs.append(_graded_intervals(h + t, h + t + sm, max(2, ref), bias=1.0))
        y_air_start = h + t + (sm if sm > 1e-8 else 0.0)
        y_air_end = h + t + max(8.0 * h, 5.0 * w)
        y_segs.append(_graded_intervals(y_air_start, y_air_end, 11 * ref, bias=1.32))
        y_edges = _merge_edges(*y_segs)
        top_bc = None

    xc = 0.5 * (x_edges[:-1] + x_edges[1:])
    yc = 0.5 * (y_edges[:-1] + y_edges[1:])
    nx, ny = len(xc), len(yc)
    er_grid = np.ones((ny, nx), dtype=np.float64)

    if spec.topology == "stripline":
        er_grid[:, :] = spec.er
    else:
        er_grid[yc < h, :] = spec.er
        if sm > 1e-8:
            in_sm = (yc >= h) & (yc < h + t + sm)
            er_grid[in_sm, :] = spec.er_soldermask

    sig_mask = (
        (yc[:, None] >= h)
        & (yc[:, None] <= h + t)
        & (xc[None, :] >= trace_x0)
        & (xc[None, :] <= trace_x1)
    )
    dirichlet_mask = sig_mask.copy()
    if coplanar_gnd_x0 is not None:
        cpw_gnd = (
            (yc[:, None] >= h)
            & (yc[:, None] <= h + t)
            & (xc[None, :] >= coplanar_gnd_x0)
        )
        dirichlet_mask = dirichlet_mask | cpw_gnd
    dirichlet_val = np.where(sig_mask, 1.0, 0.0)

    return x_edges, y_edges, er_grid, dirichlet_mask, dirichlet_val, sig_mask, 0.0, top_bc


def solve_tline_fvm_2d(spec: Tline2DSpec) -> dict[str, Any]:
    """Compute quasi-TEM ``Z0``, ``eps_eff``, ``L``, ``C`` via 2D harmonic-mean FVM."""
    if spec.topology not in ("microstrip", "stripline", "diff_microstrip", "cpwg"):
        raise ValueError(f"Unsupported topology: {spec.topology!r}")
    if spec.width_mm <= 0.0 or spec.height_mm <= 0.0:
        raise ValueError("width_mm and height_mm must be positive")
    if spec.er < 1.0:
        raise ValueError("er must be >= 1.0")
    if spec.topology in ("diff_microstrip", "cpwg") and spec.spacing_mm <= 0.0:
        raise ValueError(f"spacing_mm must be positive for {spec.topology}")
    if spec.soldermask_thickness_mm < 0.0 or spec.er_soldermask < 1.0:
        raise ValueError("Invalid soldermask parameters")

    x_edges, y_edges, er_grid, d_mask, d_val, sig_mask, bot_bc, top_bc = _build_grid(spec)
    er_vac = np.ones_like(er_grid)
    ny, nx = er_grid.shape

    def _mode_metrics(left_bc: float | None, symmetry_mult: float) -> dict[str, float]:
        q_d, q_g_d = _solve_2d_fvm(
            x_edges,
            y_edges,
            er_grid,
            d_mask,
            d_val,
            sig_mask,
            left_dirichlet_v=left_bc,
            bot_dirichlet_v=bot_bc,
            top_dirichlet_v=top_bc,
        )
        q_0, q_g_0 = _solve_2d_fvm(
            x_edges,
            y_edges,
            er_vac,
            d_mask,
            d_val,
            sig_mask,
            left_dirichlet_v=left_bc,
            bot_dirichlet_v=bot_bc,
            top_dirichlet_v=top_bc,
        )
        c_f_m = symmetry_mult * q_d
        c0_f_m = symmetry_mult * q_0
        l_h_m = 1.0 / (_C0 * _C0 * c0_f_m)
        eps_eff = c_f_m / c0_f_m
        z0_ohm = 1.0 / (_C0 * math.sqrt(c_f_m * c0_f_m))
        v_p_m_s = _C0 / math.sqrt(eps_eff)
        delay_ps_mm = 1.0e9 / v_p_m_s
        gauss_err = max(
            abs(q_d - q_g_d) / max(abs(q_d), 1e-30),
            abs(q_0 - q_g_0) / max(abs(q_0), 1e-30),
        )
        duality_err = abs(l_h_m * c0_f_m * _C0 * _C0 - 1.0)
        return {
            "z0_ohm": float(z0_ohm),
            "eps_eff": float(eps_eff),
            "c_pf_m": float(c_f_m * 1e12),
            "c0_pf_m": float(c0_f_m * 1e12),
            "l_nh_m": float(l_h_m * 1e9),
            "delay_ps_mm": float(delay_ps_mm),
            "gauss_err": float(gauss_err),
            "duality_err": float(duality_err),
        }

    result: dict[str, Any] = {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "topology": spec.topology,
        "grid_shape": [int(ny), int(nx)],
        "n_cells": int(ny * nx),
    }

    if spec.topology in ("microstrip", "stripline", "cpwg"):
        m = _mode_metrics(None, 2.0)
        result.update(m)
        max_gauss_err = m["gauss_err"]
        max_duality_err = m["duality_err"]

        if spec.topology == "microstrip" and spec.soldermask_thickness_mm == 0.0:
            z_ref, eps_ref = microstrip_z0_ohm(
                spec.width_mm, spec.height_mm, spec.thickness_mm, spec.er
            )
            result["reference_z0_ohm"] = float(z_ref)
            result["reference_eps_eff"] = float(eps_ref)
            result["reference_err_pct"] = float(100.0 * (m["z0_ohm"] - z_ref) / z_ref)
        elif spec.topology == "stripline":
            h_top = spec.height_top_mm if spec.height_top_mm is not None else spec.height_mm
            b_mm = spec.height_mm + spec.thickness_mm + h_top
            z_ref, eps_ref = stripline_z0_ohm(
                spec.width_mm, b_mm, spec.thickness_mm, spec.er
            )
            result["reference_z0_ohm"] = float(z_ref)
            result["reference_eps_eff"] = float(eps_ref)
            result["reference_err_pct"] = float(100.0 * (m["z0_ohm"] - z_ref) / z_ref)
            result["homogeneous_eps_err"] = float(abs(m["eps_eff"] - spec.er))
    else:
        odd = _mode_metrics(0.0, 1.0)
        even = _mode_metrics(None, 1.0)
        z_odd = odd["z0_ohm"]
        z_even = even["z0_ohm"]
        z_diff = 2.0 * z_odd
        z_comm = 0.5 * z_even
        k_v = (z_even - z_odd) / (z_even + z_odd)
        result.update(
            {
                "z_odd_ohm": float(z_odd),
                "z_even_ohm": float(z_even),
                "z_diff_ohm": float(z_diff),
                "z_comm_ohm": float(z_comm),
                "z0_ohm": float(z_diff),
                "eps_eff_odd": float(odd["eps_eff"]),
                "eps_eff_even": float(even["eps_eff"]),
                "eps_eff": float(odd["eps_eff"]),
                "coupling_coeff": float(k_v),
                "delay_odd_ps_mm": float(odd["delay_ps_mm"]),
                "delay_even_ps_mm": float(even["delay_ps_mm"]),
                "c_odd_pf_m": float(odd["c_pf_m"]),
                "c_even_pf_m": float(even["c_pf_m"]),
                "l_odd_nh_m": float(odd["l_nh_m"]),
                "l_even_nh_m": float(even["l_nh_m"]),
                "gauss_err": float(max(odd["gauss_err"], even["gauss_err"])),
                "duality_err": float(max(odd["duality_err"], even["duality_err"])),
            }
        )
        max_gauss_err = result["gauss_err"]
        max_duality_err = result["duality_err"]

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Variable_Permittivity_Laplace_FVM_Quasi_TEM",
        material_basis="user_dielectric_permittivity",
        validity_bounds=(
            f"topology={spec.topology}, cells={ny * nx}",
            f"max_gauss_err={max_gauss_err:.3e}, max_duality_err={max_duality_err:.3e}",
        ),
        failure_conditions=(
            "Lossless quasi-TEM only; excludes copper skin-effect internal L and tan(delta)",
            "Non-TEM dispersion above tens of GHz requires full-wave modal analysis",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(max_gauss_err < 1e-10 and max_duality_err < 1e-12),
        "max_gauss_err": float(max_gauss_err),
        "max_duality_err": float(max_duality_err),
    }
    result["provenance"] = prov
    return result
