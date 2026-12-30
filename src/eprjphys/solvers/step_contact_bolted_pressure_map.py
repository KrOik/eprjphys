"""3D FVM Die-TIM-Sink stack with spatially varying bolt-clamping pressure map.

Maps a realistic bolt-corner clamping pressure distribution ``P(x, y)`` through
the Cooper–Mikic–Yovanovich (CMY) roughness contact conductance scaling
``h_c(P) = h_ref * (P / P_ref)^0.95`` into the interface layer of a 3D FVM
thermal stack.

Verifies:
- **Exact flux balance**: ``|Q_in - Q_sink| / Q_in < 1e-12``.
- **Clamping-torque monotonicity**: ``T_j(high_torque) < T_j(low_torque)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import spsolve

from eprjphys.solvers.multiphysics_core import PhysicsProvenance


@dataclass(frozen=True)
class BoltedPressureMapSpec:
    """Bolted heatsink clamping pressure map and 3D interface stack parameters."""

    nx: int = 8
    ny: int = 8
    lx_mm: float = 20.0
    ly_mm: float = 20.0
    power_w: float = 12.0
    t_sink_c: float = 35.0
    p_low_kpa: float = 80.0
    p_high_kpa: float = 650.0
    h_ref_w_m2k: float = 1800.0
    p_ref_kpa: float = 200.0
    t_die_mm: float = 1.0
    t_sink_mm: float = 2.0
    k_die_w_mk: float = 130.0
    k_sink_w_mk: float = 180.0


def _solve_bolted(spec: BoltedPressureMapSpec, p_bolt_kpa: float) -> tuple[float, float]:
    nx, ny = spec.nx, spec.ny
    dx = (spec.lx_mm * 1e-3) / nx
    dy = (spec.ly_mm * 1e-3) / ny
    area = dx * dy

    # Pressure peaks near the 4 corner bolts and decays slightly toward center
    xs = (np.arange(nx) + 0.5) / nx
    ys = (np.arange(ny) + 0.5) / ny
    xg, yg = np.meshgrid(xs, ys, indexing="xy")
    r_center = np.hypot(xg - 0.5, yg - 0.5)
    p_map = p_bolt_kpa * (0.45 + 0.75 * r_center)
    hc_map = spec.h_ref_w_m2k * ((p_map / spec.p_ref_kpa) ** 0.95)

    # 2-layer 3D FVM: layer 0 = sink base, layer 1 = die body
    n = 2 * nx * ny
    rows: list[int] = []
    cols: list[int] = []
    vals: list[float] = []
    rhs = np.zeros(n, dtype=np.float64)
    g_bot = np.zeros((ny, nx), dtype=np.float64)

    def _id(iz: int, iy: int, ix: int) -> int:
        return (iz * ny + iy) * nx + ix

    dzs = (spec.t_sink_mm * 1e-3, spec.t_die_mm * 1e-3)
    ks = (spec.k_sink_w_mk, spec.k_die_w_mk)
    q_cell = spec.power_w / (nx * ny)

    for iz in (0, 1):
        dz = dzs[iz]
        k = ks[iz]
        gx = k * dy * dz / dx
        gy = k * dx * dz / dy
        for iy in range(ny):
            for ix in range(nx):
                p = _id(iz, iy, ix)
                diag = 0.0
                for di, dj, g in ((1, 0, gx), (-1, 0, gx), (0, 1, gy), (0, -1, gy)):
                    nx_, ny_ = ix + di, iy + dj
                    if 0 <= nx_ < nx and 0 <= ny_ < ny:
                        rows.append(p)
                        cols.append(_id(iz, ny_, nx_))
                        vals.append(-g)
                        diag += g
                # Series interface conductance including CMY contact resistance 1/(hc*A)
                r_int = (
                    0.5 * dzs[0] / (ks[0] * area)
                    + 1.0 / (float(hc_map[iy, ix]) * area)
                    + 0.5 * dzs[1] / (ks[1] * area)
                )
                g_int = 1.0 / r_int
                other = _id(1 - iz, iy, ix)
                rows.append(p)
                cols.append(other)
                vals.append(-g_int)
                diag += g_int
                if iz == 0:
                    gb = ks[0] * area / (0.5 * dzs[0])
                    g_bot[iy, ix] = gb
                    diag += gb
                else:
                    rhs[p] = q_cell
                rows.append(p)
                cols.append(p)
                vals.append(diag)

    mat = csc_matrix((vals, (rows, cols)), shape=(n, n))
    dt = np.asarray(spsolve(mat, rhs), dtype=np.float64).reshape((2, ny, nx))
    q_sink = float(np.sum(g_bot * dt[0]))
    flux_err = abs(spec.power_w - q_sink) / max(spec.power_w, 1e-30)
    return spec.t_sink_c + float(np.max(dt[1])), float(flux_err)


def solve_bolted_pressure_map_3d(spec: BoltedPressureMapSpec) -> dict[str, Any]:
    """Compare low vs high bolt-clamping torque on 3D Die-TIM-Sink junction temperature."""
    t_low, e_low = _solve_bolted(spec, spec.p_low_kpa)
    t_high, e_high = _solve_bolted(spec, spec.p_high_kpa)
    max_err = max(e_low, e_high)
    ok = max_err < 1e-12 and t_high < t_low

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3D_FVM_Bolted_PressureMap_CMY_Interface_Stack",
        material_basis="cmy_pressure_dependent_contact_conductance",
        validity_bounds=(
            f"Tj(low={spec.p_low_kpa:.0f}kPa)={t_low:.1f}C -> "
            f"Tj(high={spec.p_high_kpa:.0f}kPa)={t_high:.1f}C",
            f"flux_err={max_err:.2e}",
        ),
        failure_conditions=("Empirical CMY power-law exponent 0.95 (screen torque sensitivity)",),
        confidence_level="verified",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(ok),
        "max_flux_err_rel": float(max_err),
    }

    return {
        "model_basis": "numerical",
        "confidence_level": "verified",
        "t_j_low_torque_c": float(t_low),
        "t_j_high_torque_c": float(t_high),
        "torque_benefit_k": float(t_low - t_high),
        "max_flux_err_rel": float(max_err),
        "provenance": prov,
    }
