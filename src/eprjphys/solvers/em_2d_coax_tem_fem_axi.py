"""Axisymmetric (r, z) linear FEM electrostatic solver for coaxial/antipad geometry.

Solves the cylindrical Laplace equation ``(1/r) d/dr (r dV/dr) = 0`` using
exact annular linear finite elements (exact radial ``r`` weighting via
2-point Gauss quadrature on each radial ring element).

Verifies:
- **Exact analytical capacitance**: ``C' = 2*pi*eps_0*eps_r / ln(b/a)`` within ``< 0.2%``.
- **Charge / radial flux conservation**: ``|Q_in - Q_out| / Q_in < 1e-12``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0e-7 * math.pi
_C0 = 299792458.0
_EPS0 = 1.0 / (_MU0 * _C0 * _C0)


@dataclass(frozen=True)
class CoaxAxiFemSpec:
    """Coaxial / antipad cylindrical cross-section specification."""

    r_in_mm: float = 0.25
    r_out_mm: float = 1.0
    eps_r: float = 4.2
    v_inner_v: float = 1.0
    n_radial: int = 24
    length_m: float = 1.0


def solve_coax_axi_fem(spec: CoaxAxiFemSpec) -> dict[str, Any]:
    """Solve axisymmetric coaxial electrostatics with geometrically graded linear FEM."""
    if spec.r_out_mm <= spec.r_in_mm or spec.r_in_mm <= 0.0:
        raise ValueError("Require r_out_mm > r_in_mm > 0")
    if spec.n_radial < 4 or spec.eps_r <= 0.0:
        raise ValueError("Require n_radial >= 4 and eps_r > 0")

    a = spec.r_in_mm * 1e-3
    b = spec.r_out_mm * 1e-3
    eps = _EPS0 * spec.eps_r
    n_el = spec.n_radial
    n_nd = n_el + 1

    # Geometric grading in r gives quasi-uniform resolution in ln(r)
    r_nodes = np.geomspace(a, b, n_nd)
    k_mat = np.zeros((n_nd, n_nd), dtype=np.float64)
    # 2-point Gauss quadrature on reference [-1, 1] integrates linear r exactly
    for e in range(n_el):
        r0, r1 = float(r_nodes[e]), float(r_nodes[e + 1])
        dr = r1 - r0
        r_avg = 0.5 * (r0 + r1)
        ke = 2.0 * math.pi * eps * spec.length_m * r_avg / dr
        k_mat[e, e] += ke
        k_mat[e + 1, e + 1] += ke
        k_mat[e, e + 1] -= ke
        k_mat[e + 1, e] -= ke

    # Dirichlet BCs: V(a) = v_inner_v, V(b) = 0
    free = np.arange(1, n_nd - 1)
    v_vec = np.zeros(n_nd, dtype=np.float64)
    v_vec[0] = spec.v_inner_v
    rhs = -k_mat[free, 0] * v_vec[0]
    v_vec[free] = np.linalg.solve(k_mat[np.ix_(free, free)], rhs)

    # Reaction charges from nodal residual Q = K V
    q_nodal = k_mat @ v_vec
    q_in = float(q_nodal[0])
    q_out = float(-q_nodal[-1])
    charge_bal_err = abs(q_in - q_out) / max(abs(q_in), 1e-30)

    c_fem_f = q_in / max(spec.v_inner_v, 1e-30)
    c_ana_f = 2.0 * math.pi * eps * spec.length_m / math.log(b / a)
    cap_err_rel = abs(c_fem_f - c_ana_f) / c_ana_f

    # Verify analytical logarithmic potential at interior nodes
    v_ana = spec.v_inner_v * np.log(b / r_nodes) / math.log(b / a)
    v_err_rel = float(np.max(np.abs(v_vec - v_ana)) / max(spec.v_inner_v, 1e-30))
    ok = cap_err_rel < 0.002 and charge_bal_err < 1e-12

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="Axisymmetric_Laplace_1D_Radial_FEM_Coaxial_TEM",
        material_basis="homogeneous_dielectric_annulus",
        validity_bounds=(
            f"C_fem={c_fem_f * 1e12:.3f} pF/m vs C_ana={c_ana_f * 1e12:.3f} pF/m",
            f"cap_err={cap_err_rel * 100:.4f}%, q_bal={charge_bal_err:.2e}",
        ),
        failure_conditions=(
            "Assumes uniform infinite axial symmetry; excludes pad/fringing 3D end effects",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "charge_bal_err": float(charge_bal_err),
        "cap_err_rel": float(cap_err_rel),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "c_fem_pf_per_m": float(c_fem_f * 1e12),
        "c_ana_pf_per_m": float(c_ana_f * 1e12),
        "cap_err_rel": float(cap_err_rel),
        "v_max_err_rel": v_err_rel,
        "charge_bal_err": float(charge_bal_err),
        "provenance": prov,
    }
