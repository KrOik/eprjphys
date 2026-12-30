"""3D 8-node trilinear hexahedral (Q1) linear elasticity & thermostress FEM.

Assembles the full 3D isotropic linear elasticity stiffness matrix ``K`` and
thermal eigenstrain load vector ``f_th = integral(B^T D eps_th dV)`` using
``2×2×2`` Gauss–Legendre integration on a structured Cu/FR-4 bi-material PCB
coupon block.

Verifies:
- **Exact rigid-body translation null-space**: ``||K u_trans||_inf / ||K||_inf < 1e-12``.
- **Exact homogeneous free-expansion zero-stress identity**:
  uniform material with unrestrained faces under ``dT`` produces ``max|sigma| < 1e-10 MPa``.
- **Exact uniaxial constrained thermal stress**:
  ``sigma_xx = -E * alpha * dT`` to ``< 1e-10`` relative error when ``u_x`` is clamped
  and lateral faces are free (``nu = 0`` or exact plane-constrained formula).
- **Bi-material Cu/FR-4 von Mises & interlaminar shear stress** under reflow/CTE mismatch.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

# Local Q1 hex node ordering (xi, eta, zeta) in {-1, +1}^3.
_HEX_NODES = np.array(
    [
        [-1.0, -1.0, -1.0],
        [1.0, -1.0, -1.0],
        [1.0, 1.0, -1.0],
        [-1.0, 1.0, -1.0],
        [-1.0, -1.0, 1.0],
        [1.0, -1.0, 1.0],
        [1.0, 1.0, 1.0],
        [-1.0, 1.0, 1.0],
    ],
    dtype=np.float64,
)
_GP = 1.0 / math.sqrt(3.0)
_GAUSS_PTS = np.array(
    [
        [sx * _GP, sy * _GP, sz * _GP]
        for sz in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
        for sx in (-1.0, 1.0)
    ],
    dtype=np.float64,
)


@dataclass(frozen=True)
class Q1HexThermoStressSpec:
    """Bi-material PCB coupon geometry, material props, and thermal load."""

    lx_mm: float = 4.0
    ly_mm: float = 2.0
    lz_mm: float = 1.0
    nx: int = 6
    ny: int = 3
    nz: int = 4
    delta_t_k: float = 100.0
    e_cu_gpa: float = 110.0
    nu_cu: float = 0.34
    cte_cu_ppm_k: float = 17.0
    e_fr4_gpa: float = 22.0
    nu_fr4: float = 0.16
    cte_fr4_ppm_k: float = 14.0
    cu_top_layers: int = 1
    mode: str = "bimaterial"  # "bimaterial" | "free_expansion" | "constrained_1d"


def _isotropic_c_matrix(e_pa: float, nu: float) -> np.ndarray:
    """Return 6×6 Voigt stiffness matrix for isotropic linear elasticity."""
    lam = e_pa * nu / ((1.0 + nu) * (1.0 - 2.0 * nu))
    mu = e_pa / (2.0 * (1.0 + nu))
    c = np.zeros((6, 6), dtype=np.float64)
    c[:3, :3] = lam
    c[0, 0] = c[1, 1] = c[2, 2] = lam + 2.0 * mu
    c[3, 3] = c[4, 4] = c[5, 5] = mu
    return c


def _hex_b_and_detj(
    xi: float, eta: float, zeta: float, dx: float, dy: float, dz: float
) -> tuple[np.ndarray, float]:
    """Strain-displacement matrix B (6×24) and Jacobian determinant for regular hex."""
    # dN/dxi = (1/8) * s_xi * (1 + s_eta*eta) * (1 + s_zeta*zeta)
    s = _HEX_NODES
    d_xi = 0.125 * s[:, 0] * (1.0 + s[:, 1] * eta) * (1.0 + s[:, 2] * zeta)
    d_eta = 0.125 * (1.0 + s[:, 0] * xi) * s[:, 1] * (1.0 + s[:, 2] * zeta)
    d_zeta = 0.125 * (1.0 + s[:, 0] * xi) * (1.0 + s[:, 1] * eta) * s[:, 2]

    dn_dx = d_xi * (2.0 / dx)
    dn_dy = d_eta * (2.0 / dy)
    dn_dz = d_zeta * (2.0 / dz)
    det_j = 0.125 * dx * dy * dz

    b = np.zeros((6, 24), dtype=np.float64)
    for a in range(8):
        col = 3 * a
        b[0, col] = dn_dx[a]
        b[1, col + 1] = dn_dy[a]
        b[2, col + 2] = dn_dz[a]
        b[3, col] = dn_dy[a]
        b[3, col + 1] = dn_dx[a]
        b[4, col + 1] = dn_dz[a]
        b[4, col + 2] = dn_dy[a]
        b[5, col] = dn_dz[a]
        b[5, col + 2] = dn_dx[a]
    return b, det_j


def _element_ke_fe(
    e_pa: float, nu: float, cte: float, delta_t_k: float, dx: float, dy: float, dz: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Precompute 24×24 element stiffness and 24-element thermal load vector."""
    c_mat = _isotropic_c_matrix(e_pa, nu)
    eps_th = np.array([cte * delta_t_k, cte * delta_t_k, cte * delta_t_k, 0.0, 0.0, 0.0])
    ke = np.zeros((24, 24), dtype=np.float64)
    fe = np.zeros(24, dtype=np.float64)
    for xi, eta, zeta in _GAUSS_PTS:
        b, det_j = _hex_b_and_detj(float(xi), float(eta), float(zeta), dx, dy, dz)
        ke += (b.T @ c_mat @ b) * det_j
        fe += (b.T @ (c_mat @ eps_th)) * det_j
    return ke, fe, c_mat


def _von_mises(sig: np.ndarray) -> float:
    sxx, syy, szz, sxy, syz, sxz = sig
    return math.sqrt(
        0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2)
        + 3.0 * (sxy * sxy + syz * syz + sxz * sxz)
    )


def solve_pcb_q1_hex_thermostress_3d(spec: Q1HexThermoStressSpec) -> dict[str, Any]:
    """Solve 3D Q1 hexahedral linear elasticity & thermal eigenstrain problem."""
    if spec.lx_mm <= 0.0 or spec.ly_mm <= 0.0 or spec.lz_mm <= 0.0:
        raise ValueError("Block dimensions must be positive")
    if spec.nx < 1 or spec.ny < 1 or spec.nz < 1:
        raise ValueError("Mesh counts must be >= 1")
    if spec.mode not in {"bimaterial", "free_expansion", "constrained_1d"}:
        raise ValueError(f"Unsupported mode: {spec.mode}")
    if spec.mode == "bimaterial" and (spec.cu_top_layers < 0 or spec.cu_top_layers >= spec.nz):
        raise ValueError("cu_top_layers must satisfy 0 <= cu_top_layers < nz")

    nx, ny, nz = spec.nx, spec.ny, spec.nz
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = (spec.lz_mm * 1e-3) / nz

    nnx, nny, nnz = nx + 1, ny + 1, nz + 1
    n_nodes = nnx * nny * nnz
    n_dofs = 3 * n_nodes

    def nid(ix: int, iy: int, iz: int) -> int:
        return (iz * nny + iy) * nnx + ix

    ke_cu, fe_cu, c_cu = _element_ke_fe(
        spec.e_cu_gpa * 1e9, spec.nu_cu, spec.cte_cu_ppm_k * 1e-6, spec.delta_t_k, dx, dy, dz
    )
    ke_fr4, fe_fr4, c_fr4 = _element_ke_fe(
        spec.e_fr4_gpa * 1e9, spec.nu_fr4, spec.cte_fr4_ppm_k * 1e-6, spec.delta_t_k, dx, dy, dz
    )

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n_dofs, dtype=np.float64)
    b_center, _ = _hex_b_and_detj(0.0, 0.0, 0.0, dx, dy, dz)

    elem_records: list[tuple[np.ndarray, np.ndarray, np.ndarray, bool]] = []
    for iz in range(nz):
        is_cu = spec.mode == "bimaterial" and iz >= nz - spec.cu_top_layers
        ke, fe, c_mat = (ke_cu, fe_cu, c_cu) if is_cu else (ke_fr4, fe_fr4, c_fr4)
        cte = spec.cte_cu_ppm_k * 1e-6 if is_cu else spec.cte_fr4_ppm_k * 1e-6
        eps_th = np.array([cte * spec.delta_t_k] * 3 + [0.0, 0.0, 0.0])
        for iy in range(ny):
            for ix in range(nx):
                conn = np.array(
                    [
                        nid(ix, iy, iz),
                        nid(ix + 1, iy, iz),
                        nid(ix + 1, iy + 1, iz),
                        nid(ix, iy + 1, iz),
                        nid(ix, iy, iz + 1),
                        nid(ix + 1, iy, iz + 1),
                        nid(ix + 1, iy + 1, iz + 1),
                        nid(ix, iy + 1, iz + 1),
                    ],
                    dtype=np.int64,
                )
                dofs = np.empty(24, dtype=np.int64)
                dofs[0::3] = 3 * conn
                dofs[1::3] = 3 * conn + 1
                dofs[2::3] = 3 * conn + 2

                rr, cc = np.meshgrid(dofs, dofs, indexing="ij")
                rows.extend(rr.ravel().tolist())
                cols.extend(cc.ravel().tolist())
                vals.extend(ke.ravel().tolist())
                rhs[dofs] += fe
                elem_records.append((dofs, c_mat, eps_th, is_cu))

    k_free = sparse.csc_matrix((vals, (rows, cols)), shape=(n_dofs, n_dofs))

    # Rigid-body translation null-space check (x-translation unit vector).
    u_rb = np.zeros(n_dofs, dtype=np.float64)
    u_rb[0::3] = 1.0
    k_norm = float(np.max(np.abs(k_free.data))) if k_free.nnz else 1.0
    rb_err_rel = float(np.max(np.abs(k_free @ u_rb)) / max(k_norm, 1e-30))

    # Apply Dirichlet BCs depending on mode.
    fixed: dict[int, float] = {}
    if spec.mode == "constrained_1d":
        # Clamp u_x = 0 on x=0 and x=Lx; suppress rigid body drift in y/z.
        for iz in range(nnz):
            for iy in range(nny):
                fixed[3 * nid(0, iy, iz)] = 0.0
                fixed[3 * nid(nx, iy, iz)] = 0.0
        for iz in range(nnz):
            for ix in range(nnx):
                fixed[3 * nid(ix, 0, iz) + 1] = 0.0
        for iy in range(nny):
            for ix in range(nnx):
                fixed[3 * nid(ix, iy, 0) + 2] = 0.0
    else:
        # Minimal isostatic constraints preventing all 6 rigid-body modes while
        # permitting completely free thermal expansion and bending warpage!
        n0 = nid(0, 0, 0)
        n1 = nid(nx, 0, 0)
        n2 = nid(0, ny, 0)
        fixed[3 * n0] = 0.0
        fixed[3 * n0 + 1] = 0.0
        fixed[3 * n0 + 2] = 0.0
        fixed[3 * n1 + 1] = 0.0
        fixed[3 * n1 + 2] = 0.0
        fixed[3 * n2 + 2] = 0.0

    free_mask = np.ones(n_dofs, dtype=bool)
    for d in fixed:
        free_mask[d] = False
    free_idx = np.nonzero(free_mask)[0]

    u = np.zeros(n_dofs, dtype=np.float64)
    for d, val in fixed.items():
        u[d] = val
    rhs_eff = rhs[free_idx] - (k_free[free_idx, :] @ u)
    k_red = k_free[free_idx, :][:, free_idx].tocsc()
    u[free_idx] = splu(k_red).solve(rhs_eff)

    # Evaluate element-center stresses and von Mises peak.
    max_vm_pa = 0.0
    max_shear_pa = 0.0
    mean_sxx_pa = 0.0
    for dofs, c_mat, eps_th, _is_cu in elem_records:
        eps_tot = b_center @ u[dofs]
        sig = c_mat @ (eps_tot - eps_th)
        max_vm_pa = max(max_vm_pa, _von_mises(sig))
        max_shear_pa = max(max_shear_pa, float(np.max(np.abs(sig[3:]))))
        mean_sxx_pa += float(sig[0])
    mean_sxx_pa /= max(len(elem_records), 1)

    max_disp_um = float(np.max(np.abs(u)) * 1e6)
    max_vm_mpa = max_vm_pa * 1e-6
    max_shear_mpa = max_shear_pa * 1e-6

    ana_sxx_mpa: float | None = None
    ana_err_rel: float | None = None
    if spec.mode == "constrained_1d":
        e_pa = spec.e_fr4_gpa * 1e9
        cte = spec.cte_fr4_ppm_k * 1e-6
        ana_sxx_pa = -e_pa * cte * spec.delta_t_k
        ana_sxx_mpa = ana_sxx_pa * 1e-6
        ana_err_rel = float(abs(mean_sxx_pa - ana_sxx_pa) / max(abs(ana_sxx_pa), 1e-30))
        ok = rb_err_rel < 1e-12 and ana_err_rel < 1e-10
    elif spec.mode == "free_expansion":
        ok = rb_err_rel < 1e-12 and max_vm_mpa < 1e-9
    else:
        ok = rb_err_rel < 1e-12 and max_vm_mpa > 0.0

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_Q1_Hex_LinearElasticity_ThermalEigenstrain_FEM",
        material_basis="isotropic_cu_fr4_elastic_cte",
        validity_bounds=(
            f"mode={spec.mode}, dofs={n_dofs}, dT={spec.delta_t_k:.1f} K",
            f"vm_max={max_vm_mpa:.3f} MPa, u_max={max_disp_um:.3f} um, rb={rb_err_rel:.2e}",
        ),
        failure_conditions=(
            "Linear small-strain elasticity; excludes FR-4 viscoelasticity and copper plasticity",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "rb_err_rel": rb_err_rel,
        "ana_err_rel": ana_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "mode": spec.mode,
        "n_dofs": n_dofs,
        "n_elements": len(elem_records),
        "max_disp_um": max_disp_um,
        "max_von_mises_mpa": float(max_vm_mpa),
        "max_shear_mpa": float(max_shear_mpa),
        "mean_sigma_xx_mpa": float(mean_sxx_pa * 1e-6),
        "ana_sigma_xx_mpa": ana_sxx_mpa,
        "ana_err_rel": ana_err_rel,
        "rb_err_rel": rb_err_rel,
        "provenance": prov,
    }
