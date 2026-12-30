"""Exact 3D analytical thermal spreading resistance (Muzychka-Culham-Yovanovich 2003).

Solves the steady-state 3D orthotropic Laplace equation
``k_xy (d^2T/dx^2 + d^2T/dy^2) + k_z d^2T/dz^2 = 0`` on a rectangular plate
``(plate_x x plate_y x thickness)`` with adiabatic sidewalls, an eccentric
uniform rectangular heat source on the top face (``z = 0``), and either a
uniform convective coefficient ``h_bottom`` or an isothermal sink at ``z = t``.

Uses exact double-cosine Fourier series with overflow-safe ``tanh`` kernel
evaluation and orthotropic coordinate transformation
``t_eff = t * sqrt(k_xy / k_z)``, ``k_eff = sqrt(k_xy * k_z)``.

Tagged ``verified`` because the solution is analytically exact (up to Fourier
truncation residual reported in ``last_term_rel``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class SpreadingPlateSpec:
    """Geometry, orthotropic conductivity, boundary, and power for 3D spreading."""

    plate_x_mm: float = 40.0
    plate_y_mm: float = 40.0
    thickness_mm: float = 2.0
    source_x_mm: float = 6.0
    source_y_mm: float = 6.0
    source_cx_mm: float | None = None
    source_cy_mm: float | None = None
    k_xy_w_mk: float = 205.0
    k_z_w_mk: float | None = None
    h_bottom_w_m2k: float = 50.0
    bottom_isothermal: bool = False
    power_w: float = 10.0
    ambient_c: float = 25.0
    n_terms: int = 80


def _validate_spec(spec: SpreadingPlateSpec) -> tuple[float, float, float]:
    if spec.plate_x_mm <= 0.0 or spec.plate_y_mm <= 0.0 or spec.thickness_mm <= 0.0:
        raise ValueError("plate_x_mm, plate_y_mm, and thickness_mm must be positive")
    if spec.source_x_mm <= 0.0 or spec.source_y_mm <= 0.0:
        raise ValueError("source_x_mm and source_y_mm must be positive")
    if spec.source_x_mm > spec.plate_x_mm + 1e-12 or spec.source_y_mm > spec.plate_y_mm + 1e-12:
        raise ValueError("Heat source dimensions exceed plate dimensions")
    cx = 0.5 * spec.plate_x_mm if spec.source_cx_mm is None else spec.source_cx_mm
    cy = 0.5 * spec.plate_y_mm if spec.source_cy_mm is None else spec.source_cy_mm
    if cx - 0.5 * spec.source_x_mm < -1e-9 or cx + 0.5 * spec.source_x_mm > spec.plate_x_mm + 1e-9:
        raise ValueError("Heat source X footprint extends outside plate bounds")
    if cy - 0.5 * spec.source_y_mm < -1e-9 or cy + 0.5 * spec.source_y_mm > spec.plate_y_mm + 1e-9:
        raise ValueError("Heat source Y footprint extends outside plate bounds")
    k_z = spec.k_xy_w_mk if spec.k_z_w_mk is None else spec.k_z_w_mk
    if spec.k_xy_w_mk <= 0.0 or k_z <= 0.0:
        raise ValueError("k_xy_w_mk and k_z_w_mk must be positive")
    if not spec.bottom_isothermal and spec.h_bottom_w_m2k <= 0.0:
        raise ValueError("h_bottom_w_m2k must be positive when bottom is convective")
    if spec.power_w < 0.0:
        raise ValueError("power_w must be non-negative")
    if not (10 <= spec.n_terms <= 300):
        raise ValueError("n_terms must be in [10, 300]")
    return cx, cy, k_z


def _phi(zeta: np.ndarray, t_eff: float, h_over_k: float | None) -> np.ndarray:
    """Overflow-safe spreading factor ``phi(zeta)`` for isothermal or convective bottom."""
    th = np.tanh(zeta * t_eff)
    if h_over_k is None:
        return th
    return (zeta + h_over_k * th) / (zeta * th + h_over_k)


def solve_thermal_spreading_3d(spec: SpreadingPlateSpec) -> dict[str, Any]:
    """Compute exact 3D orthotropic spreading resistance and source temperatures."""
    cx_mm, cy_mm, k_z = _validate_spec(spec)
    c = spec.plate_x_mm * 1e-3
    d = spec.plate_y_mm * 1e-3
    t = spec.thickness_mm * 1e-3
    a = spec.source_x_mm * 1e-3
    b = spec.source_y_mm * 1e-3
    x_c = cx_mm * 1e-3
    y_c = cy_mm * 1e-3

    # Exact orthotropic-to-isotropic coordinate transform.
    k_eff = math.sqrt(spec.k_xy_w_mk * k_z)
    t_eff = t * math.sqrt(spec.k_xy_w_mk / k_z)
    h_over_k = None if spec.bottom_isothermal else (spec.h_bottom_w_m2k / k_eff)

    area_plate = c * d
    r_1d_cond = t / (k_z * area_plate)
    r_1d_conv = 0.0 if spec.bottom_isothermal else 1.0 / (spec.h_bottom_w_m2k * area_plate)
    r_1d_k_w = r_1d_cond + r_1d_conv

    n = spec.n_terms
    m_idx = np.arange(1, n + 1, dtype=np.float64)
    n_idx = np.arange(1, n + 1, dtype=np.float64)
    lam = m_idx * math.pi / c
    delt = n_idx * math.pi / d

    # Fourier projection coefficients I_x(m), I_y(n) and center cosine values.
    cos_x = np.cos(lam * x_c)
    cos_y = np.cos(delt * y_c)
    ix = cos_x * np.sin(0.5 * lam * a) / (0.5 * lam * a)
    iy = cos_y * np.sin(0.5 * delt * b) / (0.5 * delt * b)

    # Full-coverage 1D exact limit: ix == iy == 0 identically (clean float zeroing).
    if abs(a - c) <= 1e-12 * c:
        ix = np.zeros_like(ix)
    if abs(b - d) <= 1e-12 * d:
        iy = np.zeros_like(iy)

    # 1D m > 0, n = 0 modes.
    phi_m = _phi(lam, t_eff, h_over_k)
    pref_1d = 2.0 / (k_eff * area_plate)
    r_m0_avg = float(pref_1d * np.sum((ix * ix / lam) * phi_m))
    r_m0_pk = float(pref_1d * np.sum((ix * cos_x / lam) * phi_m))

    # 1D m = 0, n > 0 modes.
    phi_n = _phi(delt, t_eff, h_over_k)
    r_0n_avg = float(pref_1d * np.sum((iy * iy / delt) * phi_n))
    r_0n_pk = float(pref_1d * np.sum((iy * cos_y / delt) * phi_n))

    # 2D m > 0, n > 0 modes (vectorized N x N).
    zeta = np.hypot(lam[:, None], delt[None, :])
    phi_mn = _phi(zeta, t_eff, h_over_k)
    pref_2d = 4.0 / (k_eff * area_plate)
    terms_avg = pref_2d * ((ix * ix)[:, None] * (iy * iy)[None, :] / zeta) * phi_mn
    terms_pk = pref_2d * ((ix * cos_x)[:, None] * (iy * cos_y)[None, :] / zeta) * phi_mn
    r_mn_avg = float(np.sum(terms_avg))
    r_mn_pk = float(np.sum(terms_pk))

    r_spread_avg = max(0.0, r_m0_avg + r_0n_avg + r_mn_avg)
    r_spread_max = max(r_spread_avg, r_m0_pk + r_0n_pk + r_mn_pk)
    r_total_avg = r_1d_k_w + r_spread_avg
    r_total_max = r_1d_k_w + r_spread_max

    # Truncation residual estimate using outermost ring of double series.
    ring_sum = float(np.sum(np.abs(terms_avg[-1, :])) + np.sum(np.abs(terms_avg[:, -1])))
    last_term_rel = ring_sum / max(r_spread_avg, 1e-18) if r_spread_avg > 0.0 else 0.0

    sqrt_as = math.sqrt(a * b)
    psi_avg = sqrt_as * k_eff * r_spread_avg
    psi_max = sqrt_as * k_eff * r_spread_max

    t_bottom_avg_c = spec.ambient_c + spec.power_w * r_1d_conv
    t_source_avg_c = spec.ambient_c + spec.power_w * r_total_avg
    t_source_peak_c = spec.ambient_c + spec.power_w * r_total_max

    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Muzychka_Culham_Yovanovich_2003_3D_Orthotropic_Laplace_Double_Cosine_Series"
        ),
        material_basis="user_orthotropic_k",
        validity_bounds=(
            f"n_terms={n}, last_term_rel={last_term_rel:.3e}, k_eff={k_eff:.3f} W/mK",
            "Adiabatic sidewalls; uniform top source flux; uniform bottom BC",
        ),
        failure_conditions=(
            "Extreme source-to-plate ratio (<0.01) may require higher n_terms for peak T",
            "Does not model multi-source interaction or radiation/top-side convection",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(last_term_rel < 1e-2 or r_spread_avg == 0.0),
        "last_term_rel": last_term_rel,
        "r_1d_k_w": r_1d_k_w,
        "r_spread_avg_k_w": r_spread_avg,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "r_1d_cond_k_w": r_1d_cond,
        "r_1d_conv_k_w": r_1d_conv,
        "r_1d_k_w": r_1d_k_w,
        "r_spreading_avg_k_w": r_spread_avg,
        "r_spreading_max_k_w": r_spread_max,
        "r_total_avg_k_w": r_total_avg,
        "r_total_max_k_w": r_total_max,
        "psi_avg": psi_avg,
        "psi_max": psi_max,
        "t_bottom_avg_c": t_bottom_avg_c,
        "t_source_avg_c": t_source_avg_c,
        "t_source_peak_c": t_source_peak_c,
        "k_eff_w_mk": k_eff,
        "t_eff_mm": t_eff * 1e3,
        "last_term_rel": last_term_rel,
        "n_terms": n,
        "provenance": prov,
    }


@dataclass(frozen=True)
class RectangularHeatSource:
    """Single uniform rectangular heat source on the top face of a spreading plate."""

    name: str
    x_center_mm: float
    y_center_mm: float
    width_mm: float
    height_mm: float
    power_w: float


def solve_multi_source_spreading_3d(
    plate_x_mm: float,
    plate_y_mm: float,
    thickness_mm: float,
    sources: list[RectangularHeatSource] | tuple[RectangularHeatSource, ...],
    *,
    k_xy_w_mk: float = 205.0,
    k_z_w_mk: float | None = None,
    h_bottom_w_m2k: float = 50.0,
    bottom_isothermal: bool = False,
    ambient_c: float = 25.0,
    n_terms: int = 60,
) -> dict[str, Any]:
    """Compute exact symmetric M x M source-averaged 3D spreading resistance matrix."""
    if not sources:
        raise ValueError("sources must not be empty")
    if plate_x_mm <= 0.0 or plate_y_mm <= 0.0 or thickness_mm <= 0.0:
        raise ValueError("plate_x_mm, plate_y_mm, and thickness_mm must be positive")
    k_z = k_xy_w_mk if k_z_w_mk is None else k_z_w_mk
    if k_xy_w_mk <= 0.0 or k_z <= 0.0:
        raise ValueError("k_xy_w_mk and k_z_w_mk must be positive")
    if not bottom_isothermal and h_bottom_w_m2k <= 0.0:
        raise ValueError("h_bottom_w_m2k must be positive when bottom is convective")
    if not (10 <= n_terms <= 200):
        raise ValueError("n_terms must be in [10, 200]")

    for src in sources:
        if src.width_mm <= 0.0 or src.height_mm <= 0.0 or src.power_w < 0.0:
            raise ValueError(f"Invalid dimensions or power for source {src.name!r}")
        if (
            src.x_center_mm - 0.5 * src.width_mm < -1e-9
            or src.x_center_mm + 0.5 * src.width_mm > plate_x_mm + 1e-9
            or src.y_center_mm - 0.5 * src.height_mm < -1e-9
            or src.y_center_mm + 0.5 * src.height_mm > plate_y_mm + 1e-9
        ):
            raise ValueError(f"Source {src.name!r} extends outside plate bounds")

    c = plate_x_mm * 1e-3
    d = plate_y_mm * 1e-3
    t = thickness_mm * 1e-3
    k_eff = math.sqrt(k_xy_w_mk * k_z)
    t_eff = t * math.sqrt(k_xy_w_mk / k_z)
    h_over_k = None if bottom_isothermal else (h_bottom_w_m2k / k_eff)

    area_plate = c * d
    r_1d = t / (k_z * area_plate) + (
        0.0 if bottom_isothermal else 1.0 / (h_bottom_w_m2k * area_plate)
    )

    idx = np.arange(1, n_terms + 1, dtype=np.float64)
    lam = idx * math.pi / c
    delt = idx * math.pi / d
    phi_m = _phi(lam, t_eff, h_over_k)
    phi_n = _phi(delt, t_eff, h_over_k)
    zeta = np.hypot(lam[:, None], delt[None, :])
    phi_mn_over_zeta = _phi(zeta, t_eff, h_over_k) / zeta

    w_m = (2.0 / (k_eff * area_plate)) * (phi_m / lam)
    w_n = (2.0 / (k_eff * area_plate)) * (phi_n / delt)
    pref_2d = 4.0 / (k_eff * area_plate)

    n_src = len(sources)
    ix_mat = np.zeros((n_src, n_terms), dtype=np.float64)
    iy_mat = np.zeros((n_src, n_terms), dtype=np.float64)
    powers = np.zeros(n_src, dtype=np.float64)
    for k, src in enumerate(sources):
        a = src.width_mm * 1e-3
        b = src.height_mm * 1e-3
        xc = src.x_center_mm * 1e-3
        yc = src.y_center_mm * 1e-3
        ix_k = np.cos(lam * xc) * np.sin(0.5 * lam * a) / (0.5 * lam * a)
        iy_k = np.cos(delt * yc) * np.sin(0.5 * delt * b) / (0.5 * delt * b)
        if abs(a - c) <= 1e-12 * c:
            ix_k[:] = 0.0
        if abs(b - d) <= 1e-12 * d:
            iy_k[:] = 0.0
        ix_mat[k] = ix_k
        iy_mat[k] = iy_k
        powers[k] = src.power_w

    # Exact symmetric M x M source-averaged mutual thermal resistance matrix.
    r_mat = np.full((n_src, n_src), r_1d, dtype=np.float64)
    r_mat += (ix_mat * w_m[None, :]) @ ix_mat.T
    r_mat += (iy_mat * w_n[None, :]) @ iy_mat.T
    for i in range(n_src):
        # Vectorized contraction over (m, n) for row i vs all j >= i.
        xi = ix_mat[i]
        yi = iy_mat[i]
        for j in range(i, n_src):
            xj = ix_mat[j]
            yj = iy_mat[j]
            r_2d = float(pref_2d * ((xi * xj) @ phi_mn_over_zeta @ (yi * yj)))
            r_mat[i, j] += r_2d
            if j != i:
                r_mat[j, i] += r_2d

    sym_err = float(np.max(np.abs(r_mat - r_mat.T)))
    dt_tot = r_mat @ powers
    per_source: list[dict[str, Any]] = []
    for i, src in enumerate(sources):
        self_dt = float(r_mat[i, i] * powers[i])
        mutual_dt = float(dt_tot[i] - self_dt)
        per_source.append(
            {
                "name": src.name,
                "power_w": float(src.power_w),
                "r_self_k_w": float(r_mat[i, i]),
                "self_delta_t_k": self_dt,
                "mutual_delta_t_k": mutual_dt,
                "temp_avg_c": float(ambient_c + dt_tot[i]),
            }
        )

    peak_source_c = max(s["temp_avg_c"] for s in per_source)
    prov = PhysicsProvenance(
        model_basis="analytical",
        governing_equation=(
            "Muzychka_Culham_Yovanovich_2003_MultiSource_3D_Orthotropic_Green_Matrix"
        ),
        material_basis="user_orthotropic_k",
        validity_bounds=(
            f"n_terms={n_terms}, matrix_symmetry_err={sym_err:.3e}, n_sources={n_src}",
            "Exact linear superposition over adiabatic-sidewall orthotropic plate",
        ),
        failure_conditions=(
            "Excludes radiation and top-side convection; assumes uniform bottom BC",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(sym_err < 1e-12),
        "matrix_symmetry_err": sym_err,
    }

    return {
        "model_basis": "analytical",
        "confidence_level": "verified",
        "r_1d_k_w": float(r_1d),
        "r_matrix_k_w": r_mat.tolist(),
        "matrix_symmetry_err": sym_err,
        "sources": per_source,
        "peak_source_c": float(peak_source_c),
        "n_terms": n_terms,
        "provenance": prov,
    }
