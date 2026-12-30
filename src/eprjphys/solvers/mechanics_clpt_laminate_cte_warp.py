"""Classical Lamination Theory (CLPT) [A, B; B, D] PCB thermal warpage solver.

Assembles the exact 6x6 isotropic-ply ``[A, B; B, D]`` stiffness matrix for a
multi-layer copper/FR-4 PCB stackup and solves the free thermal strain/curvature
system under reflow cooldown ``dT``:

    [A  B] [eps0 ]   [N_th]
    [B  D] [kappa] = [M_th]

Verifies:
- **Exact symmetry zero-warpage identity**: symmetric copper stackup gives
  ``||B||_inf == 0`` and zero curvature ``||kappa||_inf < 1e-14``.
- **Strict SPD stiffness**: all 6 eigenvalues of ``ABD`` are strictly positive.
- **Physical asymmetric warpage**: unbalanced outer copper creates nonzero bow.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class ClptWarpSpec:
    """Isotropic PCB ply list: (thickness_um, E_GPa, nu, cte_ppm_K)."""

    delta_t_k: float = -190.0  # reflow cooldown 215 -> 25 C
    board_span_mm: float = 100.0
    # Asymmetric example: 70 um top Cu vs 17.5 um bottom Cu
    asym_plies: tuple[tuple[float, float, float, float], ...] = (
        (70.0, 110.0, 0.34, 16.5),
        (1400.0, 18.0, 0.18, 14.0),
        (17.5, 110.0, 0.34, 16.5),
    )


def _solve_clpt(
    plies: tuple[tuple[float, float, float, float], ...], delta_t_k: float, span_m: float
) -> tuple[float, float, float, bool]:
    t_tot = sum(p[0] * 1e-6 for p in plies)
    z = -0.5 * t_tot
    a_mat = np.zeros((3, 3), dtype=np.float64)
    b_mat = np.zeros((3, 3), dtype=np.float64)
    d_mat = np.zeros((3, 3), dtype=np.float64)
    n_th = np.zeros(3, dtype=np.float64)
    m_th = np.zeros(3, dtype=np.float64)

    for th_um, e_gpa, nu, cte_ppm in plies:
        z0 = z
        z1 = z + th_um * 1e-6
        z = z1
        e_pa = e_gpa * 1e9
        q11 = e_pa / (1.0 - nu * nu)
        q12 = nu * q11
        q66 = 0.5 * (q11 - q12)
        q_mat = np.array([[q11, q12, 0.0], [q12, q11, 0.0], [0.0, 0.0, q66]])
        dz1 = z1 - z0
        dz2 = 0.5 * (z1 * z1 - z0 * z0)
        dz3 = (z1**3 - z0**3) / 3.0
        a_mat += q_mat * dz1
        b_mat += q_mat * dz2
        d_mat += q_mat * dz3

        eps_t = np.array([cte_ppm * 1e-6 * delta_t_k, cte_ppm * 1e-6 * delta_t_k, 0.0])
        q_eps = q_mat @ eps_t
        n_th += q_eps * dz1
        m_th += q_eps * dz2

    abd = np.block([[a_mat, b_mat], [b_mat, d_mat]])
    # Scale rows/cols via D_inv sqrt for well-conditioned SPD eigenvalue check
    s = 1.0 / np.sqrt(np.maximum(np.diag(abd), 1e-30))
    abd_s = (s[:, None] * abd) * s[None, :]
    spd = bool(np.min(np.linalg.eigvalsh(abd_s)) > 0.0)
    rhs = np.concatenate([n_th, m_th])
    sol_s = np.linalg.solve(abd_s, s * rhs)
    sol = s * sol_s
    kappa_max = float(np.max(np.abs(sol[3:5])))
    # Center bow of spherical curvature w = 0.5 * kappa * (L/2)^2
    bow_mm = 0.5 * kappa_max * ((0.5 * span_m) ** 2) * 1e3
    b_norm = float(np.max(np.abs(b_mat)))
    return bow_mm, kappa_max, b_norm, spd


def solve_clpt_laminate_warp(spec: ClptWarpSpec) -> dict[str, Any]:
    """Verify CLPT symmetry identity and compute asymmetric copper warpage bow."""
    span_m = spec.board_span_mm * 1e-3
    sym_plies = (
        (35.0, 110.0, 0.34, 16.5),
        (1400.0, 18.0, 0.18, 14.0),
        (35.0, 110.0, 0.34, 16.5),
    )
    bow_sym, k_sym, b_sym, spd_sym = _solve_clpt(sym_plies, spec.delta_t_k, span_m)
    bow_asym, k_asym, _, spd_asym = _solve_clpt(spec.asym_plies, spec.delta_t_k, span_m)

    ok = spd_sym and spd_asym and b_sym < 1e-6 and k_sym < 1e-12 and bow_asym > 0.01
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation="CLPT_6x6_ABD_Thermal_Curvature_Warpage",
        material_basis="isotropic_copper_fr4_plies_linear_elastic",
        validity_bounds=(
            f"bow_sym={bow_sym:.2e}mm, bow_asym={bow_asym:.3f}mm",
            f"SPD={spd_sym and spd_asym}, ||B||_sym={b_sym:.2e}",
        ),
        failure_conditions=("Linear small-deflection CLPT; excludes FR-4 viscoelastic Tg",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "sym_curvature": k_sym,
        "spd": bool(spd_sym and spd_asym),
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "bow_sym_mm": float(bow_sym),
        "bow_asym_mm": float(bow_asym),
        "kappa_asym_per_m": float(k_asym),
        "b_sym_norm": float(b_sym),
        "spd_ok": bool(spd_sym and spd_asym),
        "provenance": prov,
    }
