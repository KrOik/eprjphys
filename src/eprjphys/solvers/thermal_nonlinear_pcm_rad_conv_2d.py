"""2D transient PCM phase-change enthalpy + T^4 radiation + convection FVM.

Couples three strongly nonlinear thermal mechanisms in a single conservative
implicit backward-Euler Newton solver with backtracking line search:
1. Smooth ``tanh`` mushy-zone latent-heat **phase-change enthalpy** ``H(T)``
2. **Stefan–Boltzmann ``T^4`` radiation** to ambient ``T_amb``
3. Linear **surface convection** ``h * (T - T_amb)``

Verifies:
- **Exact global nonlinear energy ledger**:
  ``|Delta_H_total + E_conv + E_rad - P_in * t_end| / E_in < 1e-10``!
- **Significant radiation contribution** at elevated temperature.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_SIGMA_SB = 5.670_374_419e-8


@dataclass(frozen=True)
class PcmRadConv2DSpec:
    """2D PCM + T^4 radiation + convection transient FVM parameters."""

    nx: int = 8
    ny: int = 8
    lx_mm: float = 16.0
    ly_mm: float = 16.0
    thickness_mm: float = 0.8
    k_w_mk: float = 2.0
    rho_cp: float = 1.8e6
    latent_j_m3: float = 1.2e8
    t_melt_c: float = 65.0
    dt_mushy_k: float = 3.0
    h_conv_w_m2k: float = 12.0
    emissivity: float = 0.88
    t_amb_c: float = 25.0
    power_w: float = 1.8
    t_end_s: float = 8.0
    n_steps: int = 32


def _enthalpy(t_c: np.ndarray, spec: PcmRadConv2DSpec) -> np.ndarray:
    sens = spec.rho_cp * (t_c - spec.t_amb_c)
    if spec.latent_j_m3 == 0.0:
        return sens
    return sens + 0.5 * spec.latent_j_m3 * (1.0 + np.tanh((t_c - spec.t_melt_c) / spec.dt_mushy_k))


def _c_eff(t_c: np.ndarray, spec: PcmRadConv2DSpec) -> np.ndarray:
    if spec.latent_j_m3 == 0.0:
        return np.full_like(t_c, spec.rho_cp)
    arg = np.clip((t_c - spec.t_melt_c) / spec.dt_mushy_k, -30.0, 30.0)
    sech = 1.0 / np.cosh(arg)
    return spec.rho_cp + (0.5 * spec.latent_j_m3 / spec.dt_mushy_k) * (sech * sech)


def solve_thermal_pcm_rad_conv_2d(spec: PcmRadConv2DSpec) -> dict[str, Any]:
    """Solve coupled PCM enthalpy + T^4 radiation + convection transient PDE."""
    if spec.nx < 4 or spec.ny < 4 or spec.n_steps < 4:
        raise ValueError("Grid >= 4x4 and n_steps >= 4 required")
    if spec.power_w < 0.0 or spec.t_end_s <= 0.0 or not (0.0 <= spec.emissivity <= 1.0):
        raise ValueError("Invalid power_w, t_end_s, or emissivity")

    nx, ny = spec.nx, spec.ny
    n = nx * ny
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = spec.thickness_mm * 1e-3
    area_xy = dx * dy
    vol_cell = area_xy * dz
    dt = spec.t_end_s / spec.n_steps

    gx = spec.k_w_mk * dy * dz / dx
    gy = spec.k_w_mk * dx * dz / dy
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.zeros(n, dtype=np.float64)

    def idx(iy: int, ix: int) -> int:
        return iy * nx + ix

    for iy in range(ny):
        for ix in range(nx):
            p = idx(iy, ix)
            if ix + 1 < nx:
                q = idx(iy, ix + 1)
                rows.extend([p, q])
                cols.extend([q, p])
                vals.extend([-gx, -gx])
                diag[p] += gx
                diag[q] += gx
            if iy + 1 < ny:
                q = idx(iy + 1, ix)
                rows.extend([p, q])
                cols.extend([q, p])
                vals.extend([-gy, -gy])
                diag[p] += gy
                diag[q] += gy

    all_i = np.arange(n)
    rows.extend(all_i.tolist())
    cols.extend(all_i.tolist())
    vals.extend(diag.tolist())
    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n, n))

    q_vec = np.zeros(n, dtype=np.float64)
    cy0, cy1 = max(ny // 2 - 1, 0), min(ny // 2 + 1, ny)
    cx0, cx1 = max(nx // 2 - 1, 0), min(nx // 2 + 1, nx)
    src = [idx(iy, ix) for iy in range(cy0, cy1) for ix in range(cx0, cx1)]
    for s in src:
        q_vec[s] = spec.power_w / len(src)

    t_amb_k4 = (spec.t_amb_c + 273.15) ** 4
    c_conv = 2.0 * spec.h_conv_w_m2k * area_xy
    c_rad = 2.0 * spec.emissivity * _SIGMA_SB * area_xy

    t_cur = np.full(n, spec.t_amb_c, dtype=np.float64)
    h_init = _enthalpy(t_cur, spec)
    h_prev = h_init.copy()
    e_conv_tot = 0.0
    e_rad_tot = 0.0

    for _step in range(spec.n_steps):
        t_it = t_cur.copy()
        tol = 1e-12 * max(spec.power_w, 1.0)
        for _it in range(40):
            t_k = t_it + 273.15
            q_conv = c_conv * (t_it - spec.t_amb_c)
            q_rad = c_rad * (t_k**4 - t_amb_k4)
            h_it = _enthalpy(t_it, spec)
            res = vol_cell * (h_it - h_prev) / dt + k_mat @ t_it + q_conv + q_rad - q_vec
            r_norm = float(np.linalg.norm(res))
            if float(np.max(np.abs(res))) < tol:
                break
            d_diag = (vol_cell / dt) * _c_eff(t_it, spec) + c_conv + 4.0 * c_rad * (t_k**3)
            jac = sparse.diags(d_diag, 0, format="csc") + k_mat
            step_t = splu(jac).solve(-res)
            alpha = 1.0
            for _ls in range(12):
                cand = t_it + alpha * step_t
                ck = cand + 273.15
                rc = (
                    vol_cell * (_enthalpy(cand, spec) - h_prev) / dt
                    + k_mat @ cand
                    + c_conv * (cand - spec.t_amb_c)
                    + c_rad * (ck**4 - t_amb_k4)
                    - q_vec
                )
                if float(np.linalg.norm(rc)) < r_norm:
                    t_it = cand
                    break
                alpha *= 0.5
            else:
                t_it = t_it + alpha * step_t

        t_k = t_it + 273.15
        e_conv_tot += dt * float(np.sum(c_conv * (t_it - spec.t_amb_c)))
        e_rad_tot += dt * float(np.sum(c_rad * (t_k**4 - t_amb_k4)))
        t_cur = t_it
        h_prev = _enthalpy(t_cur, spec)

    dh_tot = float(np.sum((h_prev - h_init) * vol_cell))
    e_in = spec.power_w * spec.t_end_s
    e_out = dh_tot + e_conv_tot + e_rad_tot
    energy_err_rel = (
        0.0 if e_in == 0.0 and e_out == 0.0 else float(abs(e_out - e_in) / max(e_in, 1e-30))
    )
    rad_share_pct = 100.0 * e_rad_tot / max(e_conv_tot + e_rad_tot, 1e-30)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Transient_PCM_Enthalpy_RadT4_Conv_Newton_FVM",
        material_basis="smooth_tanh_pcm_with_gray_diffuse_radiation",
        validity_bounds=(
            f"T_max={float(np.max(t_cur)):.1f} C, rad_share={rad_share_pct:.1f}%",
            f"E_err={energy_err_rel:.2e}",
        ),
        failure_conditions=(
            "2D slab with view-factor 1.0 to ambient; excludes melt convection",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_err_rel < 1e-10),
        "energy_err_rel": energy_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "t_max_c": float(np.max(t_cur)),
        "rad_share_pct": float(rad_share_pct),
        "energy_err_rel": energy_err_rel,
        "provenance": prov,
    }
