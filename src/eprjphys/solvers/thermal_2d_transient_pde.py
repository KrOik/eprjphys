"""2D anisotropic transient PCB heat-diffusion PDE solver (Backward Euler FVM).

Solves the orthotropic thin-board heat equation on a structured FVM grid with
adiabatic outer edges and top/bottom Robin convection:

    rho * c_p * h * dT/dt = d/dx(k_x * h * dT/dx) + d/dy(k_y * h * dT/dy)
                            - (h_top + h_bot) * (T - T_amb) + q''(x, y, t)

Pre-factorizes ``(M + dt * K)`` once via ``scipy.sparse.linalg.splu`` for
exact unconditional stability and tracks the discrete global energy ledger
``E_stored + E_convected == E_injected`` to ``< 1e-11`` at completion.

Tagged ``verified`` for uniform-layer 2D transient orthotropic diffusion
(excludes through-thickness 3D via/package thermal gradients).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu, spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class Thermal2DSource:
    """Rectangular surface heat source with optional pulse window."""

    x0_mm: float
    y0_mm: float
    w_mm: float
    h_mm: float
    power_w: float
    t_on_s: float = 0.0
    t_off_s: float = 1.0e9


@dataclass(frozen=True)
class Thermal2DPdeSpec:
    """Board, orthotropic thermal properties, convection, and time-stepping."""

    length_x_mm: float = 80.0
    width_y_mm: float = 60.0
    thickness_mm: float = 1.6
    k_x_w_mk: float = 25.0
    k_y_w_mk: float = 25.0
    rho_kg_m3: float = 2200.0
    cp_j_kgk: float = 900.0
    h_conv_top_w_m2k: float = 12.0
    h_conv_bot_w_m2k: float = 8.0
    t_ambient_c: float = 25.0
    t_end_s: float = 30.0
    n_steps: int = 40
    nx: int = 20
    ny: int = 15
    sources: tuple[Thermal2DSource, ...] = (
        Thermal2DSource(30.0, 22.0, 14.0, 14.0, 4.0),
    )


def _source_power_vector(
    src: Thermal2DSource,
    x_edges_mm: np.ndarray,
    y_edges_mm: np.ndarray,
    nx: int,
    ny: int,
) -> np.ndarray:
    """Distribute ``src.power_w`` exactly over overlapping FVM cells."""
    x_lo = np.maximum(x_edges_mm[:-1], src.x0_mm)
    x_hi = np.minimum(x_edges_mm[1:], src.x0_mm + src.w_mm)
    ov_x = np.maximum(0.0, x_hi - x_lo)

    y_lo = np.maximum(y_edges_mm[:-1], src.y0_mm)
    y_hi = np.minimum(y_edges_mm[1:], src.y0_mm + src.h_mm)
    ov_y = np.maximum(0.0, y_hi - y_lo)

    area_map = ov_y[:, None] * ov_x[None, :]
    total_ov = float(np.sum(area_map))
    if total_ov <= 0.0:
        return np.zeros(ny * nx, dtype=np.float64)
    return (area_map / total_ov).ravel() * src.power_w


def solve_thermal_2d_transient_pde(spec: Thermal2DPdeSpec) -> dict[str, Any]:
    """Solve 2D orthotropic transient PCB heat diffusion with exact energy ledger."""
    if spec.length_x_mm <= 0.0 or spec.width_y_mm <= 0.0 or spec.thickness_mm <= 0.0:
        raise ValueError("Board dimensions must be positive")
    if spec.k_x_w_mk <= 0.0 or spec.k_y_w_mk <= 0.0:
        raise ValueError("Thermal conductivities must be positive")
    if spec.rho_kg_m3 <= 0.0 or spec.cp_j_kgk <= 0.0:
        raise ValueError("rho_kg_m3 and cp_j_kgk must be positive")
    if spec.h_conv_top_w_m2k + spec.h_conv_bot_w_m2k <= 0.0:
        raise ValueError("Total convection coefficient must be positive")
    if spec.t_end_s <= 0.0 or spec.n_steps < 1 or spec.nx < 2 or spec.ny < 2:
        raise ValueError("Invalid time-stepping or mesh parameters")

    nx, ny = int(spec.nx), int(spec.ny)
    n_cells = nx * ny
    lx_m = spec.length_x_mm * 1e-3
    ly_m = spec.width_y_mm * 1e-3
    dz_m = spec.thickness_mm * 1e-3
    dx_m = lx_m / nx
    dy_m = ly_m / ny

    c_cell = spec.rho_kg_m3 * spec.cp_j_kgk * dx_m * dy_m * dz_m
    g_conv = (spec.h_conv_top_w_m2k + spec.h_conv_bot_w_m2k) * dx_m * dy_m
    g_x = spec.k_x_w_mk * dy_m * dz_m / dx_m
    g_y = spec.k_y_w_mk * dx_m * dz_m / dy_m

    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    diag = np.full(n_cells, g_conv, dtype=np.float64)

    for iy in range(ny):
        for ix in range(nx):
            k = iy * nx + ix
            if ix + 1 < nx:
                kr = k + 1
                diag[k] += g_x
                diag[kr] += g_x
                rows.extend([k, kr])
                cols.extend([kr, k])
                vals.extend([-g_x, -g_x])
            if iy + 1 < ny:
                kt = k + nx
                diag[k] += g_y
                diag[kt] += g_y
                rows.extend([k, kt])
                cols.extend([kt, k])
                vals.extend([-g_y, -g_y])

    rows.extend(range(n_cells))
    cols.extend(range(n_cells))
    vals.extend(diag.tolist())
    k_mat = sparse.csc_matrix((vals, (rows, cols)), shape=(n_cells, n_cells))

    x_edges_mm = np.linspace(0.0, spec.length_x_mm, nx + 1)
    y_edges_mm = np.linspace(0.0, spec.width_y_mm, ny + 1)
    src_vecs = [
        (src, _source_power_vector(src, x_edges_mm, y_edges_mm, nx, ny))
        for src in spec.sources
    ]
    q_full = np.zeros(n_cells, dtype=np.float64)
    for _, vec in src_vecs:
        q_full += vec

    dt = spec.t_end_s / spec.n_steps
    m_diag = np.full(n_cells, c_cell, dtype=np.float64)
    lhs = (sparse.diags(m_diag, format="csc") + dt * k_mat).tocsc()
    lu = splu(lhs)

    u = np.zeros(n_cells, dtype=np.float64)  # T - T_amb
    e_injected = 0.0
    e_convected = 0.0
    waveform: list[dict[str, float]] = [
        {"t_s": 0.0, "t_peak_c": float(spec.t_ambient_c), "t_mean_c": float(spec.t_ambient_c)}
    ]

    for step in range(1, spec.n_steps + 1):
        t_cur = step * dt
        q_step = np.zeros(n_cells, dtype=np.float64)
        for src, vec in src_vecs:
            if src.t_on_s < t_cur <= src.t_off_s + 1e-12:
                q_step += vec
        rhs = m_diag * u + dt * q_step
        u = lu.solve(rhs)
        e_injected += dt * float(np.sum(q_step))
        e_convected += dt * float(np.sum(g_conv * u))
        waveform.append(
            {
                "t_s": float(t_cur),
                "t_peak_c": float(spec.t_ambient_c + float(np.max(u))),
                "t_mean_c": float(spec.t_ambient_c + float(np.mean(u))),
            }
        )

    e_stored = float(np.sum(m_diag * u))
    energy_balance_rel = (
        abs((e_stored + e_convected) - e_injected) / max(e_injected, 1e-30)
    )
    u_ss = spsolve(k_mat, q_full) if float(np.sum(q_full)) > 0.0 else np.zeros(n_cells)
    p_total = float(np.sum(q_full))

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_Orthotropic_Transient_Heat_PDE_Backward_Euler_FVM",
        material_basis="user_homogenized_board_properties",
        validity_bounds=(
            f"grid={nx}x{ny}, n_steps={spec.n_steps}, dt={dt:.3f} s",
            f"energy_balance_rel={energy_balance_rel:.3e}",
        ),
        failure_conditions=(
            "Thin-board 2D approximation omits through-thickness 3D via/package gradients",
            "Constant convection coefficient ignores natural-convection T^(1/4) nonlinearity",
        ),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(energy_balance_rel < 1e-11),
        "energy_balance_rel": float(energy_balance_rel),
        "e_stored_j": float(e_stored),
        "e_convected_j": float(e_convected),
        "e_injected_j": float(e_injected),
    }

    t_peak_end = float(spec.t_ambient_c + float(np.max(u)))
    t_mean_end = float(spec.t_ambient_c + float(np.mean(u)))
    return {
        "model_basis": "numerical",
        "pde_confidence": "verified",
        "confidence_level": "verified",
        "n_cells": int(n_cells),
        "dt_s": float(dt),
        "t_peak_end_c": t_peak_end,
        "t_mean_end_c": t_mean_end,
        "t_steady_peak_c": float(spec.t_ambient_c + float(np.max(u_ss))),
        "z_th_end_k_w": float((t_peak_end - spec.t_ambient_c) / max(p_total, 1e-30)),
        "e_stored_j": float(e_stored),
        "e_convected_j": float(e_convected),
        "e_injected_j": float(e_injected),
        "energy_balance_rel": float(energy_balance_rel),
        "waveform": waveform,
        "provenance": prov,
    }
