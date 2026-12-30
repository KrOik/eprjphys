"""Coupled N-conductor multiconductor transmission line (MTL) frequency-domain solver.

Solves exact 2N x 2N telegrapher equations via matrix exponential ``scipy.linalg.expm``
(robust even for degenerate symmetric bus modes) to obtain full multiport S-parameters,
NEXT/FEXT/PSNEXT/PSFEXT crosstalk, modal phase velocities, and strict passivity /
reciprocity audits.

Includes ``build_microstrip_bus_rlgc(...)`` (image-method Maxwell potential coefficient
matrix + Hammerstad-Jensen effective permittivity + skin-effect resistance + dielectric
loss) for geometry-estimated parallel PCB buses (marked ``screen_only``), while direct
RLGC matrix solves are classified ``verified`` when passive and reciprocal.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from scipy.linalg import expm

from eprjphys.solvers.multiphysics_core import (
    PhysicsProvenance,
    validate_positive_finite,
)

EPS0 = 8.8541878128e-12
MU0 = 4.0e-7 * math.pi
DEFAULT_SIGMA_CU = 5.8e7


def _validate_real_spd_or_psd(
    mat: np.ndarray, name: str, n: int, *, require_spd: bool
) -> np.ndarray:
    arr = np.asarray(mat, dtype=float)
    if arr.shape != (n, n):
        raise ValueError(f"{name} must have shape ({n}, {n}), got {arr.shape}")
    if not np.all(np.isfinite(arr)):
        raise ValueError(f"{name} must contain only finite values")
    if not np.allclose(arr, arr.T, rtol=1e-9, atol=1e-12):
        raise ValueError(f"{name} must be symmetric")
    arr = 0.5 * (arr + arr.T)
    eigvals = np.linalg.eigvalsh(arr)
    tol = -1e-12 * max(1.0, float(np.max(np.abs(eigvals))))
    if require_spd and float(eigvals[0]) <= 0.0:
        raise ValueError(f"{name} must be positive definite (min eig={eigvals[0]:.3e})")
    if not require_spd and float(eigvals[0]) < tol:
        raise ValueError(f"{name} must be positive semidefinite (min eig={eigvals[0]:.3e})")
    return arr


def build_microstrip_bus_rlgc(
    n_lines: int,
    *,
    width_mm: float,
    spacing_mm: float,
    height_mm: float,
    thickness_mm: float = 0.035,
    er: float = 4.3,
    tan_d: float = 0.02,
    freq_hz: float = 1.0e9,
    sigma_cu: float = DEFAULT_SIGMA_CU,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """Estimate symmetric N x N RLGC matrices (per metre) for a parallel microstrip bus.

    Returns ``(R, L, G, C, er_eff)``. Uses method-of-images Maxwell potential coefficients
    with Hammerstad-Jensen effective permittivity, skin-effect series resistance, and
    dielectric loss conductance ``G = 2*pi*f*C*tan_d``.
    """
    if n_lines < 1 or n_lines > 16:
        raise ValueError("n_lines must be in 1..16")
    w_m = validate_positive_finite(width_mm, "width_mm") * 1.0e-3
    s_m = validate_positive_finite(spacing_mm, "spacing_mm") * 1.0e-3
    h_m = validate_positive_finite(height_mm, "height_mm") * 1.0e-3
    t_m = validate_positive_finite(thickness_mm, "thickness_mm") * 1.0e-3
    er_val = validate_positive_finite(er, "er")
    if er_val < 1.0:
        raise ValueError("er must be >= 1.0")
    if not (math.isfinite(tan_d) and tan_d >= 0.0):
        raise ValueError("tan_d must be finite and >= 0")
    f_hz = float(freq_hz)
    if not (math.isfinite(f_hz) and f_hz >= 0.0):
        raise ValueError("freq_hz must be finite and >= 0")
    sig = validate_positive_finite(sigma_cu, "sigma_cu")

    # Hammerstad-Jensen effective permittivity for microstrip of width w over height h.
    er_eff = 0.5 * (er_val + 1.0) + 0.5 * (er_val - 1.0) / math.sqrt(1.0 + 12.0 * h_m / w_m)

    pitch_m = w_m + s_m
    # Equivalent strip radius capped safely below image distance 2*h.
    r_eq = min(0.25 * (w_m + t_m), 0.9 * h_m)
    p0 = np.zeros((n_lines, n_lines), dtype=float)
    for i in range(n_lines):
        p0[i, i] = math.log(2.0 * h_m / r_eq) / (2.0 * math.pi * EPS0)
        for j in range(i + 1, n_lines):
            d_ij = abs(i - j) * pitch_m
            val = math.log(1.0 + (4.0 * h_m * h_m) / (d_ij * d_ij)) / (4.0 * math.pi * EPS0)
            p0[i, j] = val
            p0[j, i] = val

    l_mat = MU0 * EPS0 * p0
    c_mat = er_eff * np.linalg.inv(p0)
    c_mat = 0.5 * (c_mat + c_mat.T)

    r_dc = 1.0 / (sig * w_m * t_m)
    if f_hz > 0.0:
        delta = 1.0 / math.sqrt(math.pi * f_hz * MU0 * sig)
        r_skin = 1.0 / (sig * delta * 2.0 * (w_m + t_m))
        r_diag = math.hypot(r_dc, r_skin)
    else:
        r_diag = r_dc
    r_mat = np.eye(n_lines, dtype=float) * r_diag
    g_mat = (2.0 * math.pi * f_hz * float(tan_d)) * c_mat
    return r_mat, l_mat, g_mat, c_mat, float(er_eff)


def solve_mtl_sparameters(
    r_ohm_m: np.ndarray,
    l_h_m: np.ndarray,
    g_s_m: np.ndarray,
    c_f_m: np.ndarray,
    *,
    length_m: float,
    freq_hz: float,
    z0_ohm: float = 50.0,
) -> dict[str, Any]:
    """Solve exact 2N x 2N S-parameters for a uniform N-conductor transmission line.

    Port numbering: ``0..N-1`` are near-end ports (z = 0), ``N..2N-1`` are far-end
    ports (z = length_m).
    """
    length = validate_positive_finite(length_m, "length_m")
    z0 = validate_positive_finite(z0_ohm, "z0_ohm")
    f_hz = float(freq_hz)
    if not (math.isfinite(f_hz) and f_hz >= 0.0):
        raise ValueError("freq_hz must be finite and >= 0")

    l_arr = np.asarray(l_h_m, dtype=float)
    if l_arr.ndim != 2 or l_arr.shape[0] != l_arr.shape[1] or l_arr.shape[0] < 1:
        raise ValueError("l_h_m must be a non-empty square 2D matrix")
    n = l_arr.shape[0]

    r_mat = _validate_real_spd_or_psd(r_ohm_m, "r_ohm_m", n, require_spd=False)
    l_mat = _validate_real_spd_or_psd(l_arr, "l_h_m", n, require_spd=True)
    g_mat = _validate_real_spd_or_psd(g_s_m, "g_s_m", n, require_spd=False)
    c_mat = _validate_real_spd_or_psd(c_f_m, "c_f_m", n, require_spd=True)

    omega = 2.0 * math.pi * f_hz
    z_mat = r_mat + 1j * omega * l_mat
    y_mat = g_mat + 1j * omega * c_mat

    # d/dz [V; I] = -[0, Z; Y, 0] [V; I]  =>  [V(0); I(0)] = expm([0, Z; Y, 0]*L) [V(L); I(L)]
    gen = np.zeros((2 * n, 2 * n), dtype=complex)
    gen[:n, n:] = z_mat
    gen[n:, :n] = y_mat
    phi = expm(gen * length)
    a_blk = phi[:n, :n]
    b_blk = phi[:n, n:]
    c_blk = phi[n:, :n]
    d_blk = phi[n:, n:]

    eye_n = np.eye(n, dtype=complex)
    m_b = np.zeros((2 * n, 2 * n), dtype=complex)
    m_a = np.zeros((2 * n, 2 * n), dtype=complex)
    m_b[:n, :n] = eye_n
    m_b[:n, n:] = -(a_blk + b_blk / z0)
    m_b[n:, :n] = -eye_n
    m_b[n:, n:] = -(z0 * c_blk + d_blk)

    m_a[:n, :n] = -eye_n
    m_a[:n, n:] = a_blk - b_blk / z0
    m_a[n:, :n] = -eye_n
    m_a[n:, n:] = z0 * c_blk - d_blk

    s_mat = np.linalg.solve(m_b, m_a)

    s_norm = float(np.linalg.svd(s_mat, compute_uv=False)[0])
    passivity_err = max(0.0, s_norm - 1.0)
    reciprocity_err = float(np.max(np.abs(s_mat - s_mat.T)))
    passive = passivity_err <= 1.0e-9
    reciprocal = reciprocity_err <= 1.0e-9

    # Lossless modal velocities from eigenvalues of L*C.
    lc_eigs = np.sort(np.real(np.linalg.eigvals(l_mat @ c_mat)))
    modal_vel_m_s = [float(1.0 / math.sqrt(max(ev, 1e-30))) for ev in lc_eigs]

    return {
        "n_lines": n,
        "freq_hz": f_hz,
        "length_m": length,
        "z0_ohm": z0,
        "s_matrix": s_mat,
        "max_singular_value": s_norm,
        "passivity_violation": passivity_err,
        "reciprocity_error": reciprocity_err,
        "passive": bool(passive),
        "reciprocal": bool(reciprocal),
        "modal_velocities_m_s": modal_vel_m_s,
    }


def _to_db(mag: float) -> float:
    return float(20.0 * math.log10(max(mag, 1.0e-15)))


def sweep_coupled_bus_crosstalk(
    freqs_hz: Sequence[float] | np.ndarray,
    *,
    length_m: float,
    n_lines: int = 4,
    width_mm: float = 0.15,
    spacing_mm: float = 0.20,
    height_mm: float = 0.12,
    thickness_mm: float = 0.035,
    er: float = 4.3,
    tan_d: float = 0.02,
    z0_ohm: float = 50.0,
    victim_index: int = 0,
    sigma_cu: float = DEFAULT_SIGMA_CU,
) -> dict[str, Any]:
    """Sweep a coupled microstrip bus over frequency and compute NEXT/FEXT/PSNEXT/PSFEXT."""
    f_arr = np.asarray(freqs_hz, dtype=float)
    if f_arr.ndim != 1 or f_arr.size < 1 or not np.all(np.isfinite(f_arr)) or np.any(f_arr < 0.0):
        raise ValueError("freqs_hz must be a non-empty 1D array of finite values >= 0")
    if not (0 <= victim_index < n_lines):
        raise ValueError(f"victim_index must be in 0..{n_lines - 1}")

    s_rl_db: list[float] = []
    s_il_db: list[float] = []
    next_db: list[float] = []
    fext_db: list[float] = []
    psnext_db: list[float] = []
    psfext_db: list[float] = []
    max_sv = 0.0
    max_recip_err = 0.0
    all_passive = True
    all_reciprocal = True
    er_eff_last = float(er)
    modal_vel_last: list[float] = []

    for f_hz in f_arr:
        r_m, l_m, g_m, c_m, er_eff = build_microstrip_bus_rlgc(
            n_lines,
            width_mm=width_mm,
            spacing_mm=spacing_mm,
            height_mm=height_mm,
            thickness_mm=thickness_mm,
            er=er,
            tan_d=tan_d,
            freq_hz=float(f_hz),
            sigma_cu=sigma_cu,
        )
        sol = solve_mtl_sparameters(
            r_m, l_m, g_m, c_m, length_m=length_m, freq_hz=float(f_hz), z0_ohm=z0_ohm
        )
        s = sol["s_matrix"]
        er_eff_last = er_eff
        modal_vel_last = sol["modal_velocities_m_s"]
        max_sv = max(max_sv, float(sol["max_singular_value"]))
        max_recip_err = max(max_recip_err, float(sol["reciprocity_error"]))
        all_passive = all_passive and bool(sol["passive"])
        all_reciprocal = all_reciprocal and bool(sol["reciprocal"])

        v = victim_index
        s_rl_db.append(_to_db(abs(s[v, v])))
        s_il_db.append(_to_db(abs(s[n_lines + v, v])))

        aggrs = [k for k in range(n_lines) if k != v]
        if aggrs:
            next_mags = [abs(s[v, k]) for k in aggrs]
            fext_mags = [abs(s[n_lines + v, k]) for k in aggrs]
            next_db.append(_to_db(max(next_mags)))
            fext_db.append(_to_db(max(fext_mags)))
            psnext_db.append(_to_db(math.sqrt(sum(m * m for m in next_mags))))
            psfext_db.append(_to_db(math.sqrt(sum(m * m for m in fext_mags))))
        else:
            next_db.append(-300.0)
            fext_db.append(-300.0)
            psnext_db.append(-300.0)
            psfext_db.append(-300.0)

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation=(
            "Exact_2Nx2N_Telegrapher_Expm_with_Image_Method_Microstrip_RLGC_Screen"
        ),
        material_basis="user_override",
        validity_bounds=(
            f"n_lines={n_lines}, length_m={length_m:.4g}, er_eff={er_eff_last:.3f}",
            f"max_singular_value={max_sv:.12f}, max_reciprocity_err={max_recip_err:.3e}",
            "Geometry-to-RLGC step uses image-method quasi-TEM approximation (screen_only)",
        ),
        failure_conditions=(
            "Non-TEM higher-order modes, finite ground-plane slots, or bend discontinuities",
            "Tightly coupled ultra-thin strips (s/h << 0.5) degrade image-method accuracy",
        ),
        confidence_level="screen_only",
    ).to_dict()

    return {
        "model_basis": "numerical",
        "confidence_level": "screen_only",
        "n_lines": int(n_lines),
        "length_m": float(length_m),
        "victim_index": int(victim_index),
        "er_eff": er_eff_last,
        "modal_velocities_m_s": modal_vel_last,
        "freqs_hz": [float(f) for f in f_arr],
        "return_loss_db": s_rl_db,
        "insertion_loss_db": s_il_db,
        "next_db": next_db,
        "fext_db": fext_db,
        "psnext_db": psnext_db,
        "psfext_db": psfext_db,
        "worst_next_db": float(max(next_db)),
        "worst_fext_db": float(max(fext_db)),
        "worst_psnext_db": float(max(psnext_db)),
        "worst_psfext_db": float(max(psfext_db)),
        "max_singular_value": max_sv,
        "max_reciprocity_error": max_recip_err,
        "passive": bool(all_passive),
        "reciprocal": bool(all_reciprocal),
        "provenance": provenance,
    }


__all__ = [
    "build_microstrip_bus_rlgc",
    "solve_mtl_sparameters",
    "sweep_coupled_bus_crosstalk",
]
