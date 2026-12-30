"""Coupled nonlinear PCB-to-enclosure steady-state thermal network solver.

Models a 3-node nonlinear thermal system ``[T_pcb, T_air_int, T_wall_out]``
(with wall conduction ``T_wall_in = T_wall_out + Q_wall * t_wall / (k_wall * A_wall)``):
- Node 1 (PCB): ``Q_pcb_air_conv + Q_pcb_wall_rad = P_total``
- Node 2 (Internal Air): ``Q_pcb_air_conv = Q_air_wall_conv + Q_vent``
- Node 3 (Enclosure Wall): ``Q_air_wall_conv + Q_pcb_wall_rad = Q_ext_conv + Q_ext_rad``

Includes exact two-surface diffuse-gray enclosure radiation, temperature-dependent
natural convection (or external forced convection), wall conduction across
``aluminum``, ``steel``, or ``abs_plastic``, and optional fan ventilation airflow.

Solved via ``scipy.optimize.root`` with exact global & nodal energy residuals
``< 1e-10``. Overall prediction is tagged ``screen_only`` (lumped 3-node network).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.optimize import root

from eprjphys.solvers.multiphysics_core import PhysicsProvenance

_SIGMA_SB = 5.670374419e-8
_CFM_TO_M3_S = 0.00047194745

_WALL_K_W_MK: dict[str, float] = {
    "aluminum": 167.0,
    "steel": 16.0,
    "abs_plastic": 0.20,
}


@dataclass(frozen=True)
class EnclosureThermalSpec:
    """Geometry, material, radiation, and airflow settings for an electronics enclosure."""

    power_w: float = 15.0
    box_x_mm: float = 150.0
    box_y_mm: float = 100.0
    box_z_mm: float = 40.0
    wall_thickness_mm: float = 2.0
    wall_material: Literal["aluminum", "steel", "abs_plastic"] = "aluminum"
    pcb_area_cm2: float = 100.0
    eps_pcb: float = 0.85
    eps_wall_in: float = 0.85
    eps_wall_out: float = 0.85
    ambient_c: float = 25.0
    ext_air_velocity_m_s: float = 0.0
    vent_airflow_cfm: float = 0.0


def _validate_spec(spec: EnclosureThermalSpec) -> float:
    if spec.power_w < 0.0:
        raise ValueError("power_w must be non-negative")
    if spec.box_x_mm <= 0.0 or spec.box_y_mm <= 0.0 or spec.box_z_mm <= 0.0:
        raise ValueError("Enclosure dimensions must be positive")
    if spec.wall_thickness_mm <= 0.0 or spec.pcb_area_cm2 <= 0.0:
        raise ValueError("wall_thickness_mm and pcb_area_cm2 must be positive")
    if spec.wall_material not in _WALL_K_W_MK:
        raise ValueError(f"Unsupported wall_material: {spec.wall_material!r}")
    for name, eps in (
        ("eps_pcb", spec.eps_pcb),
        ("eps_wall_in", spec.eps_wall_in),
        ("eps_wall_out", spec.eps_wall_out),
    ):
        if not (0.01 <= eps <= 1.0):
            raise ValueError(f"{name} must be in [0.01, 1.0]")
    if spec.ext_air_velocity_m_s < 0.0 or spec.vent_airflow_cfm < 0.0:
        raise ValueError("Airflow parameters must be non-negative")
    return _WALL_K_W_MK[spec.wall_material]


def solve_enclosure_thermal_box(spec: EnclosureThermalSpec) -> dict[str, Any]:
    """Solve coupled nonlinear 3-node PCB-air-enclosure steady-state temperatures."""
    k_wall = _validate_spec(spec)
    lx = spec.box_x_mm * 1e-3
    ly = spec.box_y_mm * 1e-3
    lz = spec.box_z_mm * 1e-3
    t_wall = spec.wall_thickness_mm * 1e-3

    a_wall = 2.0 * (lx * ly + lx * lz + ly * lz)
    a_pcb_both = 2.0 * (spec.pcb_area_cm2 * 1e-4)
    r_wall_cond = t_wall / (k_wall * a_wall)

    # Exact two-surface diffuse gray enclosure radiation factor (m^2).
    rad_denom = (
        (1.0 - spec.eps_pcb) / (spec.eps_pcb * a_pcb_both)
        + 1.0 / a_pcb_both
        + (1.0 - spec.eps_wall_in) / (spec.eps_wall_in * a_wall)
    )
    a_rad_int = 1.0 / rad_denom

    l_char = max(0.01, min(lx, ly))
    t_amb = spec.ambient_c
    t_amb_k = t_amb + 273.15
    v_dot = spec.vent_airflow_cfm * _CFM_TO_M3_S

    def h_natural(dt_k: float, scale: float = 1.0) -> float:
        return scale * 1.42 * (max(abs(dt_k), 0.1) / l_char) ** 0.25

    def h_external(dt_k: float) -> float:
        h_nat = h_natural(dt_k, 1.0)
        if spec.ext_air_velocity_m_s <= 0.0:
            return h_nat
        h_frc = 5.7 + 3.8 * spec.ext_air_velocity_m_s
        return (h_nat**3 + h_frc**3) ** (1.0 / 3.0)

    def fluxes(x: np.ndarray) -> tuple[float, float, float, float, float, float, float]:
        t_pcb, t_air, t_wo = float(x[0]), float(x[1]), float(x[2])
        # External heat rejection from outer wall surface.
        h_ext = h_external(t_wo - t_amb)
        q_ext_conv = h_ext * a_wall * (t_wo - t_amb)
        t_wo_k = max(200.0, t_wo + 273.15)
        q_ext_rad = spec.eps_wall_out * _SIGMA_SB * a_wall * (t_wo_k**4 - t_amb_k**4)
        q_wall = q_ext_conv + q_ext_rad
        t_wi = t_wo + q_wall * r_wall_cond

        # Internal convection boosted mildly by enclosure fan ventilation.
        vent_boost = 1.0 + 0.6 * math.sqrt(spec.vent_airflow_cfm)
        h_ip = h_natural(t_pcb - t_air, 1.05 * vent_boost)
        h_iw = h_natural(t_air - t_wi, 0.90 * vent_boost)
        q_pcb_air = h_ip * a_pcb_both * (t_pcb - t_air)
        q_air_wall = h_iw * a_wall * (t_air - t_wi)

        t_air_k = max(200.0, t_air + 273.15)
        rho_air = 101325.0 / (287.058 * t_air_k)
        q_vent = rho_air * v_dot * 1005.0 * (t_air - t_amb)

        t_pcb_k = max(200.0, t_pcb + 273.15)
        t_wi_k = max(200.0, t_wi + 273.15)
        q_pcb_rad = _SIGMA_SB * a_rad_int * (t_pcb_k**4 - t_wi_k**4)
        return q_pcb_air, q_pcb_rad, q_air_wall, q_vent, q_ext_conv, q_ext_rad, t_wi

    def residual(x: np.ndarray) -> np.ndarray:
        q_pa, q_pr, q_aw, q_v, q_ec, q_er, _ = fluxes(x)
        return np.array(
            [
                (q_pa + q_pr) - spec.power_w,
                q_pa - (q_aw + q_v),
                (q_aw + q_pr) - (q_ec + q_er),
            ],
            dtype=np.float64,
        )

    if spec.power_w == 0.0:
        x_sol = np.array([t_amb, t_amb, t_amb], dtype=np.float64)
        converged = True
    else:
        x0 = np.array([t_amb + 35.0, t_amb + 20.0, t_amb + 10.0], dtype=np.float64)
        sol = root(residual, x0, method="hybr", tol=1e-12)
        x_sol = sol.x
        converged = bool(sol.success)

    q_pa, q_pr, q_aw, q_v, q_ec, q_er, t_wi = fluxes(x_sol)
    res_vec = residual(x_sol)
    max_nodal_err_w = float(np.max(np.abs(res_vec)))
    q_rejected_w = q_ec + q_er + q_v
    global_err_rel = abs(q_rejected_w - spec.power_w) / max(spec.power_w, 1e-12)
    nodal_err_rel = max_nodal_err_w / max(spec.power_w, 1e-12)

    prov = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="3Node_Nonlinear_PCB_Air_Enclosure_Conv_WallCond_GrayRad_Vent",
        material_basis=f"enclosure_{spec.wall_material}",
        validity_bounds=(
            f"global_energy_rel={global_err_rel:.3e}, max_nodal_rel={nodal_err_rel:.3e}",
            f"converged={converged}, a_wall_cm2={a_wall * 1e4:.1f}",
        ),
        failure_conditions=(
            "Lumped isothermal PCB/air/wall nodes omit internal hot-spot stratification",
            "Assumes fully mixed ventilation flow without recirculation dead zones",
        ),
        confidence_level="screen_only",
    ).to_dict()
    prov["conservation"] = {
        "passed": bool(converged and global_err_rel < 1e-9 and nodal_err_rel < 1e-9),
        "global_energy_rel": global_err_rel,
        "max_nodal_rel": nodal_err_rel,
    }

    return {
        "wall_material": spec.wall_material,
        "t_pcb_avg_c": float(x_sol[0]),
        "t_air_int_c": float(x_sol[1]),
        "t_wall_in_c": float(t_wi),
        "t_wall_out_c": float(x_sol[2]),
        "q_pcb_conv_w": float(q_pa),
        "q_pcb_rad_w": float(q_pr),
        "q_vent_w": float(q_v),
        "q_ext_conv_w": float(q_ec),
        "q_ext_rad_w": float(q_er),
        "r_wall_cond_k_w": float(r_wall_cond),
        "global_energy_rel": float(global_err_rel),
        "max_nodal_rel": float(nodal_err_rel),
        "converged": converged,
        "confidence_level": "screen_only",
        "provenance": prov,
    }
