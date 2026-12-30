"""1D nonlinear transient electro-thermal PCB trace & fuse-link PDE solver.

Solves the 1D finite-volume heat equation with temperature-dependent copper
resistivity, optional smooth apparent-heat-capacity latent heat of fusion
(``205 kJ/kg`` across ``1073-1093 C``), optional substrate convective cooling,
and either isothermal or adiabatic trace ends via implicit Backward Euler +
Newton iteration using banded tridiagonal solves (``scipy.linalg.solve_banded``).

Tracks an exact discrete energy ledger (Joule input = stored enthalpy + end
conduction loss + substrate loss) verified to ``< 1e-8``.

``pde_confidence`` is ``verified``; overall results are ``verified`` for pure
copper adiabatic/isothermal-end benchmarks (``h_sub_w_m2k == 0``) and
``screen_only`` when lumped substrate cooling is enabled.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.linalg import solve_banded

from eprjphys.solvers.copper_fusing import CU_MELT_TEMP_C
from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_RHO_CU_20C = 1.7241e-8
_K_CU_W_MK = 385.0
_RHO_MASS_KG_M3 = 8960.0
_CP_CU_J_KGK = 385.0
_LATENT_HEAT_J_KG = 205.0e3
_MELT_HALF_BAND_K = 10.0


@dataclass(frozen=True)
class TraceFuse1DSpec:
    """Geometry, current pulse, boundary, and discretization for 1D trace fuse PDE."""

    length_mm: float = 20.0
    width_mm: float = 0.5
    neck_width_mm: float | None = None
    neck_length_mm: float = 4.0
    thickness_mm: float = 0.035
    current_a: float = 20.0
    duration_ms: float = 10.0
    dt_ms: float = 0.2
    n_cells: int = 40
    ambient_c: float = 25.0
    end_bc: Literal["isothermal", "adiabatic"] = "isothermal"
    h_sub_w_m2k: float = 25.0
    tcr_per_k: float = 0.00393
    include_latent_heat: bool = True


def _validate_spec(spec: TraceFuse1DSpec) -> None:
    if spec.length_mm <= 0.0 or spec.width_mm <= 0.0 or spec.thickness_mm <= 0.0:
        raise ValueError("length_mm, width_mm, and thickness_mm must be positive")
    if spec.neck_width_mm is not None:
        if spec.neck_width_mm <= 0.0 or spec.neck_width_mm > spec.width_mm:
            raise ValueError("neck_width_mm must be in (0, width_mm]")
        if not (0.0 < spec.neck_length_mm < spec.length_mm):
            raise ValueError("neck_length_mm must be in (0, length_mm)")
    if spec.current_a < 0.0 or spec.duration_ms <= 0.0 or spec.dt_ms <= 0.0:
        raise ValueError("current_a must be >= 0; duration_ms and dt_ms must be > 0")
    if spec.n_cells < 8 or spec.n_cells > 400:
        raise ValueError("n_cells must be in [8, 400]")
    if spec.end_bc not in ("isothermal", "adiabatic"):
        raise ValueError(f"Unsupported end_bc: {spec.end_bc!r}")
    if spec.h_sub_w_m2k < 0.0 or spec.tcr_per_k < 0.0:
        raise ValueError("h_sub_w_m2k and tcr_per_k must be non-negative")


def _cp_eff_and_enthalpy(
    t_c: np.ndarray, t_ref_c: float, include_latent: bool
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(cp_eff_j_kgk, h_j_kg)`` with smooth triangle latent-heat bump."""
    cp = np.full_like(t_c, _CP_CU_J_KGK, dtype=np.float64)
    enth = _CP_CU_J_KGK * (t_c - t_ref_c)
    if not include_latent:
        return cp, enth

    t_lo = CU_MELT_TEMP_C - _MELT_HALF_BAND_K
    peak_cp = _LATENT_HEAT_J_KG / _MELT_HALF_BAND_K  # triangle area = 0.5 * 2*band * peak = L_f

    def bump_cp(t: np.ndarray) -> np.ndarray:
        dist = np.abs(t - CU_MELT_TEMP_C)
        return np.where(dist < _MELT_HALF_BAND_K, peak_cp * (1.0 - dist / _MELT_HALF_BAND_K), 0.0)

    def bump_int(t: np.ndarray) -> np.ndarray:
        # Exact antiderivative of triangle bump from -inf to t.
        u = np.clip(t - t_lo, 0.0, 2.0 * _MELT_HALF_BAND_K)
        half = _MELT_HALF_BAND_K
        left = 0.5 * (peak_cp / half) * (np.minimum(u, half) ** 2)
        ur = np.maximum(0.0, u - half)
        right = peak_cp * ur - 0.5 * (peak_cp / half) * (ur**2)
        return left + right

    cp = cp + bump_cp(t_c)
    enth = enth + (bump_int(t_c) - bump_int(np.full_like(t_c, t_ref_c)))
    return cp, enth


def simulate_trace_thermal_fuse_1d(spec: TraceFuse1DSpec) -> dict[str, Any]:
    """Solve 1D nonlinear transient electro-thermal trace & fuse-link PDE."""
    _validate_spec(spec)
    n = spec.n_cells
    length_m = spec.length_mm * 1.0e-3
    dx = length_m / n
    t_cu_m = spec.thickness_mm * 1.0e-3
    xc_mm = (np.arange(n) + 0.5) * (spec.length_mm / n)

    w_mm = np.full(n, spec.width_mm, dtype=np.float64)
    if spec.neck_width_mm is not None:
        x_mid = 0.5 * spec.length_mm
        in_neck = np.abs(xc_mm - x_mid) <= 0.5 * spec.neck_length_mm
        w_mm[in_neck] = spec.neck_width_mm
    w_m = w_mm * 1.0e-3
    area_m2 = w_m * t_cu_m
    vol_m3 = area_m2 * dx
    mass_kg = _RHO_MASS_KG_M3 * vol_m3

    # Harmonic-mean axial face conductance between neighboring cells.
    g_face = (
        2.0
        * _K_CU_W_MK
        * area_m2[:-1]
        * area_m2[1:]
        / (dx * (area_m2[:-1] + area_m2[1:]))
    )
    g_end_l = (2.0 * _K_CU_W_MK * area_m2[0] / dx) if spec.end_bc == "isothermal" else 0.0
    g_end_r = (2.0 * _K_CU_W_MK * area_m2[-1] / dx) if spec.end_bc == "isothermal" else 0.0
    g_sub = spec.h_sub_w_m2k * w_m * dx

    i2_rho0_vol = (spec.current_a**2) * _RHO_CU_20C * dx / area_m2
    t_amb = spec.ambient_c
    t_cur = np.full(n, t_amb, dtype=np.float64)
    _, h_prev = _cp_eff_and_enthalpy(t_cur, t_amb, spec.include_latent_heat)

    dt_s = spec.dt_ms * 1.0e-3
    n_steps = max(1, int(math.ceil(spec.duration_ms / spec.dt_ms)))
    dt_s = (spec.duration_ms * 1.0e-3) / n_steps

    e_joule_j = 0.0
    e_end_loss_j = 0.0
    e_sub_loss_j = 0.0
    melted = False
    t_melt_ms: float | None = None
    peak_history_c: list[float] = [float(t_amb)]
    times_ms: list[float] = [0.0]

    for step in range(1, n_steps + 1):
        def _eval_res_and_diag(
            t_vec: np.ndarray, h_ref: np.ndarray = h_prev
        ) -> tuple[np.ndarray, np.ndarray]:
            cp_v, h_v = _cp_eff_and_enthalpy(t_vec, t_amb, spec.include_latent_heat)
            p_v = i2_rho0_vol * (1.0 + spec.tcr_per_k * (t_vec - 20.0))
            dp_v = i2_rho0_vol * spec.tcr_per_k
            r_v = mass_kg * (h_v - h_ref) / dt_s - p_v + g_sub * (t_vec - t_amb)
            d_v = mass_kg * cp_v / dt_s - dp_v + g_sub
            fl = g_face * (t_vec[1:] - t_vec[:-1])
            r_v[:-1] -= fl
            r_v[1:] += fl
            d_v[:-1] += g_face
            d_v[1:] += g_face
            if g_end_l > 0.0:
                r_v[0] += g_end_l * (t_vec[0] - t_amb)
                d_v[0] += g_end_l
            if g_end_r > 0.0:
                r_v[-1] += g_end_r * (t_vec[-1] - t_amb)
                d_v[-1] += g_end_r
            return r_v, d_v

        t_new = t_cur.copy()
        for _it in range(60):
            res, diag = _eval_res_and_diag(t_new)
            res_norm = float(np.linalg.norm(res))
            if res_norm < 1.0e-11:
                break
            ab = np.zeros((3, n), dtype=np.float64)
            ab[0, 1:] = -g_face
            ab[1, :] = diag
            ab[2, :-1] = -g_face
            delta = solve_banded((1, 1), ab, -res)
            # Backtracking line search stabilizes jumps across the latent-heat band.
            step_scale = 1.0
            accepted = False
            while step_scale >= 1.0e-3:
                cand = t_new + step_scale * delta
                cand_res, _ = _eval_res_and_diag(cand)
                if float(np.linalg.norm(cand_res)) < res_norm:
                    t_new = cand
                    accepted = True
                    break
                step_scale *= 0.5
            if not accepted:
                t_new = t_new + 0.1 * np.clip(delta, -8.0, 8.0)
            if float(np.max(np.abs(step_scale * delta))) < 1.0e-10:
                break

        _, h_prev = _cp_eff_and_enthalpy(t_new, t_amb, spec.include_latent_heat)
        p_j_step = i2_rho0_vol * (1.0 + spec.tcr_per_k * (t_new - 20.0))
        e_joule_j += float(np.sum(p_j_step)) * dt_s
        e_end_loss_j += (
            g_end_l * (float(t_new[0]) - t_amb) + g_end_r * (float(t_new[-1]) - t_amb)
        ) * dt_s
        e_sub_loss_j += float(np.sum(g_sub * (t_new - t_amb))) * dt_s
        t_cur = t_new

        t_ms = step * dt_s * 1.0e3
        t_pk = float(np.max(t_cur))
        times_ms.append(t_ms)
        peak_history_c.append(t_pk)

        if not melted and t_pk >= CU_MELT_TEMP_C:
            melted = True
            t_melt_ms = t_ms
            break

    _, h_final = _cp_eff_and_enthalpy(t_cur, t_amb, spec.include_latent_heat)
    e_stored_j = float(np.sum(mass_kg * h_final))
    energy_err_j = abs((e_stored_j + e_end_loss_j + e_sub_loss_j) - e_joule_j)
    energy_rel = energy_err_j / max(e_joule_j, 1.0e-12)
    pde_ok = energy_rel < 1.0e-8
    overall_conf = "verified" if (pde_ok and spec.h_sub_w_m2k == 0.0) else "screen_only"

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="1D_Nonlinear_Transient_FVM_ElectroThermal_LatentHeat_BE",
        material_basis="iec60028_cu_solid_latent_205kJkg",
        validity_bounds=(
            f"energy_balance_rel={energy_rel:.3e}, n_cells={n}, dt_ms={dt_s * 1e3:.4f}",
            f"end_bc={spec.end_bc}, h_sub={spec.h_sub_w_m2k} W/m2K",
        ),
        failure_conditions=(
            "Post-melt arc quenching, vaporization, and 2D FR-4 heat spreading not modeled",
        ),
        confidence_level=overall_conf,
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(pde_ok),
        "energy_balance_rel": energy_rel,
        "pde_confidence": "verified" if pde_ok else "screen_only",
    }

    return {
        "peak_temp_c": float(np.max(t_cur)),
        "final_time_ms": float(times_ms[-1]),
        "melted": melted,
        "t_melt_ms": t_melt_ms,
        "e_joule_j": e_joule_j,
        "e_stored_j": e_stored_j,
        "e_end_loss_j": e_end_loss_j,
        "e_sub_loss_j": e_sub_loss_j,
        "energy_balance_rel": energy_rel,
        "x_mm": [float(v) for v in xc_mm],
        "temp_profile_c": [float(v) for v in t_cur],
        "times_ms": times_ms,
        "peak_history_c": peak_history_c,
        "pde_confidence": "verified" if pde_ok else "screen_only",
        "confidence_level": overall_conf,
        "provenance": prov,
    }
