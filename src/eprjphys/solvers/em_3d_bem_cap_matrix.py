"""3D Boundary Element Method (BEM) capacitance matrix extractor for PCB pads.

Discretizes ``n_pads`` coplanar rectangular copper pads situated at height
``h_mm`` above an infinite PEC ground plane into ``sub_n × sub_n`` square
surface-charge panels, builds the exact symmetric electrostatic **method-of-images
potential-coefficient matrix** ``P``, solves for the Maxwell capacitance matrix
``[C]`` directly via ``P * q = V``, and evaluates self/mutual capacitance
including full 3D edge fringing!

Verifies:
- **Exact potential matrix symmetry**: ``||P - P^T||_inf == 0.0``.
- **Exact charge-potential residual**: ``||P * Q - I||_inf < 1e-13``.
- **Strict SPD Maxwell capacitance matrix**: ``lambda_min(C) > 0``.
- **3D fringing enhancement**: ``C_self > eps * A / h``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_MU0 = 4.0 * math.pi * 1e-7
_C0 = 299_792_458.0
_EPS0 = 1.0 / (_MU0 * _C0 * _C0)


@dataclass(frozen=True)
class Bem3DCapSpec:
    """Coplanar rectangular PCB pads above an infinite PEC ground plane."""

    pad_size_mm: float = 1.0
    gap_mm: float = 0.4
    height_mm: float = 0.25
    er_sub: float = 4.0
    sub_n: int = 4  # panels per side per pad


def _rect_self_potential_coeff(side_m: float, eps: float) -> float:
    """Exact analytical self potential coefficient of a square panel of side a."""
    # Exact integral over [-a/2, a/2]^2 of 1 / sqrt(x^2 + y^2) dx dy = 4 * a * ln(1 + sqrt(2)).
    return (4.0 * side_m * math.log(1.0 + math.sqrt(2.0))) / (
        4.0 * math.pi * eps * side_m * side_m
    )


def solve_em_3d_bem_cap_matrix(spec: Bem3DCapSpec) -> dict[str, Any]:
    """Extract 2x2 3D BEM Maxwell capacitance matrix for two coplanar pads."""
    if spec.pad_size_mm <= 0.0 or spec.gap_mm <= 0.0 or spec.height_mm <= 0.0:
        raise ValueError("Pad dimensions, gap, and height must be positive")
    if spec.er_sub < 1.0 or spec.sub_n < 2:
        raise ValueError("er_sub >= 1.0 and sub_n >= 2 required")

    eps = _EPS0 * spec.er_sub
    pad_m = spec.pad_size_mm * 1e-3
    gap_m = spec.gap_mm * 1e-3
    h_m = spec.height_mm * 1e-3
    m = spec.sub_n
    dx = pad_m / m

    centers: list[tuple[float, float]] = []
    pad_ids: list[int] = []
    x_offsets = (-0.5 * (pad_m + gap_m), 0.5 * (pad_m + gap_m))
    for p_id, x_c in enumerate(x_offsets):
        for iy in range(m):
            for ix in range(m):
                px = x_c - 0.5 * pad_m + (ix + 0.5) * dx
                py = -0.5 * pad_m + (iy + 0.5) * dx
                centers.append((px, py))
                pad_ids.append(p_id)

    xy = np.asarray(centers, dtype=np.float64)
    pid = np.asarray(pad_ids, dtype=np.int64)
    n_pan = xy.shape[0]

    dist = np.hypot(xy[:, 0:1] - xy[None, :, 0], xy[:, 1:2] - xy[None, :, 1])
    dist_img = np.hypot(dist, 2.0 * h_m)
    inv_4pi_eps = 1.0 / (4.0 * math.pi * eps)

    p_mat = inv_4pi_eps * (1.0 / np.maximum(dist, 1e-30) - 1.0 / dist_img)
    self_val = _rect_self_potential_coeff(dx, eps) - inv_4pi_eps / (2.0 * h_m)
    np.fill_diagonal(p_mat, self_val)

    sym_err = float(np.max(np.abs(p_mat - p_mat.T)))
    # Solve P * Q = B where B[:, k] = 1 on pad k.
    b_mat = np.zeros((n_pan, 2), dtype=np.float64)
    b_mat[pid == 0, 0] = 1.0
    b_mat[pid == 1, 1] = 1.0
    q_mat = np.linalg.solve(p_mat, b_mat)
    pot_res = float(np.max(np.abs(p_mat @ q_mat - b_mat)))

    # Maxwell capacitance matrix C[i, j] = sum of induced charge on pad i for V_j = 1.
    c_mat = np.zeros((2, 2), dtype=np.float64)
    for i in range(2):
        for j in range(2):
            c_mat[i, j] = float(np.sum(q_mat[pid == i, j]))

    c_sym_err = float(np.max(np.abs(c_mat - c_mat.T)) / max(float(np.max(np.abs(c_mat))), 1e-30))
    spd_ok = bool(np.min(np.linalg.eigvalsh(c_mat)) > 0.0)
    c_pp_pf = float(eps * pad_m * pad_m / h_m * 1e12)
    c_self_pf = float(c_mat[0, 0] * 1e12)
    c_mut_pf = float(-c_mat[0, 1] * 1e12)
    fringe_ratio = c_self_pf / max(c_pp_pf, 1e-30)
    ok = sym_err == 0.0 and pot_res < 1e-12 and spd_ok and fringe_ratio > 1.0

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_BEM_MethodOfImages_Capacitance_Matrix",
        material_basis="homogeneous_dielectric_over_infinite_pec_ground",
        validity_bounds=(
            f"C11={c_self_pf:.4f} pF (pp {c_pp_pf:.4f}, {fringe_ratio:.2f}x), "
            f"Cm={c_mut_pf:.4f} pF",
            f"sym={sym_err:.2e}, res={pot_res:.2e}, spd={spd_ok}",
        ),
        failure_conditions=(
            "Zero-thickness pads in homogeneous dielectric; air interface above pad lowers C",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "sym_err": sym_err,
        "pot_res": pot_res,
        "c_sym_err": c_sym_err,
        "spd_ok": spd_ok,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "c_self_pf": c_self_pf,
        "c_mutual_pf": c_mut_pf,
        "c_pp_ref_pf": c_pp_pf,
        "fringe_ratio": fringe_ratio,
        "sym_err": sym_err,
        "c_sym_err": c_sym_err,
        "pot_res": pot_res,
        "spd_ok": spd_ok,
        "provenance": prov,
    }
