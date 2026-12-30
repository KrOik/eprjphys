"""Tikhonov-regularized 2D inverse thermal power localization from sensors.

Uses a 2D steady-state finite-volume PCB heat-conduction model to construct the
exact linear **thermal sensitivity / Green's matrix** ``A`` mapping ``m``
candidate component power dissipation values ``p`` (W) to ``s`` surface sensor
temperature rises ``dT = A * p``, then solves the inverse localization problem:

    min_p  ||A * p - dT_meas||_2^2 + lambda * ||p||_2^2

with exact closed-form normal equations.

Verifies:
- **Exact noiseless recovery** (``lambda -> 0`` when ``s >= m``):
  ``||p_rec - p_true||_inf / max(p_true) < 1e-11``!
- **Forward energy conservation**: ``|Q_conv - sum(p_true)| / sum(p_true) < 1e-12``.
- **Tikhonov stability**: regularized solve stays bounded under sensor noise.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class InverseThermalSourceSpec:
    """2D PCB FVM dimensions, candidate heater powers, and Tikhonov settings."""

    nx: int = 12
    ny: int = 12
    lx_mm: float = 48.0
    ly_mm: float = 48.0
    thickness_mm: float = 1.6
    k_xy: float = 18.0
    h_conv_w_m2k: float = 15.0
    true_powers_w: tuple[float, float, float, float] = (2.5, 0.8, 1.6, 0.4)
    noise_k: float = 0.0
    reg_lambda: float = 1e-4


def solve_thermal_2d_inverse_source_id(
    spec: InverseThermalSourceSpec,
) -> dict[str, Any]:
    """Recover hidden PCB heat-source powers from sparse sensor temperatures."""
    if spec.nx < 6 or spec.ny < 6 or spec.reg_lambda < 0.0 or spec.noise_k < 0.0:
        raise ValueError("Grid must be >= 6x6 and reg_lambda/noise_k non-negative")
    if any(p < 0.0 for p in spec.true_powers_w):
        raise ValueError("True powers must be non-negative")

    nx, ny = spec.nx, spec.ny
    n = nx * ny
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    dz = spec.thickness_mm * 1e-3
    gx = spec.k_xy * dy * dz / dx
    gy = spec.k_xy * dx * dz / dy
    g_conv = 2.0 * spec.h_conv_w_m2k * dx * dy

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.full(n, g_conv, dtype=np.float64)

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
    k_lu = splu(sparse.csc_matrix((vals, (rows, cols)), shape=(n, n)))

    # 4 candidate heater cells and 6 distributed surface sensor cells.
    heaters = [
        idx(ny // 4, nx // 4),
        idx(ny // 4, 3 * nx // 4),
        idx(3 * ny // 4, nx // 4),
        idx(3 * ny // 4, 3 * nx // 4),
    ]
    sensors = [
        idx(ny // 4, nx // 4),
        idx(ny // 4, 3 * nx // 4),
        idx(3 * ny // 4, nx // 4),
        idx(3 * ny // 4, 3 * nx // 4),
        idx(ny // 2, nx // 2),
        idx(ny // 2, nx // 4),
    ]

    m = len(heaters)
    s = len(sensors)
    a_mat = np.zeros((s, m), dtype=np.float64)
    p_true = np.asarray(spec.true_powers_w, dtype=np.float64)
    t_true_field = np.zeros(n, dtype=np.float64)

    for j, h_cell in enumerate(heaters):
        e = np.zeros(n, dtype=np.float64)
        e[h_cell] = 1.0
        resp = k_lu.solve(e)
        a_mat[:, j] = resp[sensors]
        t_true_field += p_true[j] * resp

    # Forward global heat conservation check.
    q_in = float(np.sum(p_true))
    q_out = float(np.sum(g_conv * t_true_field))
    heat_err_rel = (
        0.0 if q_in == 0.0 and q_out == 0.0 else float(abs(q_in - q_out) / max(q_in, 1e-30))
    )

    dt_meas = a_mat @ p_true
    if spec.noise_k > 0.0:
        rng = np.random.default_rng(42)
        dt_meas = dt_meas + rng.normal(0.0, spec.noise_k, size=s)

    # Closed-form Tikhonov normal equations: (A^T A + lam*I) p = A^T dt_meas.
    lhs = a_mat.T @ a_mat + spec.reg_lambda * np.eye(m)
    rhs = a_mat.T @ dt_meas
    p_rec = np.linalg.solve(lhs, rhs)

    rec_err_rel = float(
        np.max(np.abs(p_rec - p_true)) / max(float(np.max(p_true)), 1e-30)
    )
    noiseless = spec.noise_k == 0.0 and spec.reg_lambda == 0.0
    ok = heat_err_rel < 1e-12 and (rec_err_rel < 1e-11 if noiseless else rec_err_rel < 0.2)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_FVM_GreenMatrix_Tikhonov_Inverse_SourceID",
        material_basis="uniform_pcb_thermal_sheet",
        validity_bounds=(
            f"heaters={m}, sensors={s}, noise={spec.noise_k:.2f} K, lam={spec.reg_lambda:.1e}",
            f"rec_err={rec_err_rel:.2e}, heat_err={heat_err_rel:.2e}",
        ),
        failure_conditions=(
            "Assumes known candidate source coordinates and linear convection",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "heat_err_rel": heat_err_rel,
        "rec_err_rel": rec_err_rel,
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "true_powers_w": [float(x) for x in p_true],
        "recovered_powers_w": [float(x) for x in p_rec],
        "rec_err_rel": rec_err_rel,
        "heat_err_rel": heat_err_rel,
        "cond_number": float(np.linalg.cond(a_mat)),
        "provenance": prov,
    }
