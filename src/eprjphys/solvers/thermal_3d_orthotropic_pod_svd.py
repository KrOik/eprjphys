"""POD-SVD parametric reduced-order model for orthotropic PCB thermal h-sweeps.

Builds a snapshot matrix by solving a 2D orthotropic steady thermal conduction
system across a convection coefficient ``h`` sweep, extracts the optimal POD
basis via thin SVD, and evaluates an unseen intermediate ``h_test`` via
Galerkin projection ``(V^T K(h) V) a = V^T b``.

Verifies:
- **Orthonormality**: ``||V^T V - I||_inf < 1e-13``.
- **Energy capture**: ``sum(s[:r]^2) / sum(s^2) > 0.9999``.
- **Unseen reconstruction accuracy**: relative L2 error vs full-order solve ``< 1%``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class PodThermalSweepSpec:
    """Orthotropic 2D thermal plate parameters and convection sweep range."""

    nx: int = 16
    ny: int = 16
    lx_m: float = 0.08
    ly_m: float = 0.06
    thickness_m: float = 0.0016
    kx_w_mk: float = 22.0
    ky_w_mk: float = 18.0
    power_w: float = 3.0
    t_amb_c: float = 25.0
    h_samples: tuple[float, ...] = (5.0, 10.0, 20.0, 40.0, 65.0, 90.0)
    h_test: float = 28.0
    n_modes: int = 3


def _assemble_plate(
    spec: PodThermalSweepSpec, h_conv: float
) -> tuple[csc_matrix, np.ndarray]:
    nx, ny = spec.nx, spec.ny
    dx = spec.lx_m / nx
    dy = spec.ly_m / ny
    area = dx * dy
    gx = spec.kx_w_mk * spec.thickness_m * dy / dx
    gy = spec.ky_w_mk * spec.thickness_m * dx / dy
    gh = 2.0 * h_conv * area  # top + bottom convection

    n = nx * ny
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.full(n, gh * spec.t_amb_c, dtype=np.float64)

    # Centered heat source covering middle 2x2 block of cells
    ix0, ix1 = nx // 2 - 1, nx // 2
    iy0, iy1 = ny // 2 - 1, ny // 2
    q_cell = spec.power_w / 4.0

    for iy in range(ny):
        for ix in range(nx):
            p = iy * nx + ix
            diag = gh
            if ix > 0:
                rows.append(p)
                cols.append(p - 1)
                vals.append(-gx)
                diag += gx
            if ix + 1 < nx:
                rows.append(p)
                cols.append(p + 1)
                vals.append(-gx)
                diag += gx
            if iy > 0:
                rows.append(p)
                cols.append(p - nx)
                vals.append(-gy)
                diag += gy
            if iy + 1 < ny:
                rows.append(p)
                cols.append(p + nx)
                vals.append(-gy)
                diag += gy
            rows.append(p)
            cols.append(p)
            vals.append(diag)
            if ix0 <= ix <= ix1 and iy0 <= iy <= iy1:
                rhs[p] += q_cell

    return csc_matrix((vals, (rows, cols)), shape=(n, n)), rhs


def solve_pod_thermal_sweep(spec: PodThermalSweepSpec) -> dict[str, Any]:
    """Compute POD-SVD basis over h-sweep and validate Galerkin ROM at h_test."""
    if spec.nx < 4 or spec.ny < 4 or len(spec.h_samples) < 2:
        raise ValueError("Invalid grid or snapshot sample count")
    if spec.n_modes < 1 or spec.n_modes > len(spec.h_samples):
        raise ValueError("n_modes must be in [1, len(h_samples)]")

    snaps = []
    for h_val in spec.h_samples:
        k_mat, rhs = _assemble_plate(spec, h_val)
        snaps.append(np.asarray(spsolve(k_mat, rhs), dtype=np.float64) - spec.t_amb_c)
    s_mat = np.column_stack(snaps)

    u_mat, s_vals, _ = np.linalg.svd(s_mat, full_matrices=False)
    r = spec.n_modes
    v_pod = u_mat[:, :r]

    orth_err = float(np.max(np.abs(v_pod.T @ v_pod - np.eye(r))))
    total_e = float(np.sum(s_vals**2))
    energy_capture = float(np.sum(s_vals[:r] ** 2) / max(total_e, 1e-30))

    # Test unseen intermediate convection coefficient
    k_test, rhs_test = _assemble_plate(spec, spec.h_test)
    dt_full = np.asarray(spsolve(k_test, rhs_test), dtype=np.float64) - spec.t_amb_c
    rhs_dt = rhs_test - k_test @ np.full(spec.nx * spec.ny, spec.t_amb_c)

    k_rom = v_pod.T @ (k_test @ v_pod)
    b_rom = v_pod.T @ rhs_dt
    a_rom = np.linalg.solve(k_rom, b_rom)
    dt_rom = v_pod @ a_rom

    recon_err_rel = float(
        np.linalg.norm(dt_rom - dt_full) / max(np.linalg.norm(dt_full), 1e-30)
    )
    ok = orth_err < 1e-13 and energy_capture > 0.9999 and recon_err_rel < 0.01

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="POD_SVD_Galerkin_ROM_2D_Orthotropic_Conduction",
        material_basis="parametric_orthotropic_pcb_plate",
        validity_bounds=(
            f"DOF {spec.nx * spec.ny}->{r}, energy={energy_capture * 100:.4f}%",
            f"unseen_h={spec.h_test:.1f}, recon_err={recon_err_rel:.2e}",
        ),
        failure_conditions=(
            "Extrapolation far outside sampled h range may lose Galerkin accuracy",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "orth_err": orth_err,
        "recon_err_rel": recon_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "n_full": spec.nx * spec.ny,
        "n_modes": r,
        "energy_capture": energy_capture,
        "orth_err": orth_err,
        "recon_err_rel": recon_err_rel,
        "t_max_full_c": float(spec.t_amb_c + np.max(dt_full)),
        "t_max_rom_c": float(spec.t_amb_c + np.max(dt_rom)),
        "provenance": prov,
    }
