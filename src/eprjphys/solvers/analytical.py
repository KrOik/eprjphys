"""Closed-form analytical benchmarks for copper traces, vias, and current capacity."""

from __future__ import annotations

import math
from dataclasses import dataclass

from eprjphys.core.units import CU_ALPHA_20C, CU_RHO_20C


@dataclass(frozen=True, slots=True)
class TraceAnalyticalResult:
    resistance_ohm: float
    voltage_drop_v: float
    joule_power_w: float
    current_density_a_per_mm2: float


def copper_resistivity(temp_c: float = 25.0) -> float:
    """Linear temperature-dependent copper resistivity rho(T) in Ohm*m."""
    return CU_RHO_20C * (1.0 + CU_ALPHA_20C * (temp_c - 20.0))


def trace_dc_resistance_ohm(
    length_m: float,
    width_m: float,
    thickness_m: float,
    temp_c: float = 25.0,
) -> float:
    """Exact DC resistance R = rho(T) * L / (W * t) for a uniform rectangular trace."""
    if length_m <= 0 or width_m <= 0 or thickness_m <= 0:
        raise ValueError("Trace dimensions must be positive.")
    return copper_resistivity(temp_c) * length_m / (width_m * thickness_m)


def trace_ir_drop_and_power(
    length_m: float,
    width_m: float,
    thickness_m: float,
    current_a: float,
    temp_c: float = 25.0,
) -> TraceAnalyticalResult:
    """Compute exact DC resistance, IR-drop, Joule heating, and current density."""
    r_ohm = trace_dc_resistance_ohm(length_m, width_m, thickness_m, temp_c=temp_c)
    v_drop = abs(current_a) * r_ohm
    power_w = (current_a**2) * r_ohm
    area_mm2 = (width_m * thickness_m) * 1.0e6
    j_a_per_mm2 = abs(current_a) / area_mm2
    return TraceAnalyticalResult(
        resistance_ohm=r_ohm,
        voltage_drop_v=v_drop,
        joule_power_w=power_w,
        current_density_a_per_mm2=j_a_per_mm2,
    )


def via_barrel_resistance_ohm(
    drill_diam_m: float,
    plating_thickness_m: float,
    barrel_length_m: float,
    temp_c: float = 25.0,
) -> float:
    """Cylindrical copper-plated via barrel DC resistance."""
    if drill_diam_m <= 0 or plating_thickness_m <= 0 or barrel_length_m <= 0:
        raise ValueError("Via dimensions must be positive.")
    outer_r = drill_diam_m / 2.0
    inner_r = max(outer_r - plating_thickness_m, 0.0)
    cross_section = math.pi * (outer_r**2 - inner_r**2)
    return copper_resistivity(temp_c) * barrel_length_m / cross_section


def ipc2152_approx_current_a(
    cross_section_mil2: float,
    delta_t_c: float,
    internal: bool = False,
) -> float:
    """Conservative baseline current capacity estimate (IPC-2221/2152 style correlation).

    Intended for fast pre-check screening only; actual board capacity depends
    strongly on nearby copper planes, board thickness, and airflow.
    """
    if cross_section_mil2 <= 0 or delta_t_c <= 0:
        raise ValueError("Cross-section and temperature rise must be positive.")
    k = 0.024 if internal else 0.048
    return k * (delta_t_c**0.44) * (cross_section_mil2**0.725)


@dataclass(frozen=True, slots=True)
class TwoResistorThermalResult:
    """Exact closed-form JEDEC 2-Resistor (2R) thermal network steady-state solution."""

    junction_temp_c: float
    board_temp_c: float
    case_temp_c: float
    heat_to_board_w: float
    heat_to_top_w: float
    heat_to_board_ratio: float
    r_eff_ja_c_per_w: float


def two_resistor_junction_analytical(
    power_w: float,
    theta_jb_c_per_w: float,
    theta_jc_c_per_w: float,
    r_board_to_amb_c_per_w: float,
    r_top_to_amb_c_per_w: float,
    ambient_temp_c: float = 25.0,
) -> TwoResistorThermalResult:
    """Exact closed-form steady-state solution for a JEDEC 2-Resistor thermal network.

    Models two parallel heat-transfer branches from a junction node ``J`` dissipating
    ``power_w`` to ambient ``ambient_temp_c``:
    - Board branch: ``J --(theta_jb)--> Board --(r_board_to_amb)--> Ambient``
    - Top/case branch: ``J --(theta_jc)--> Case --(r_top_to_amb)--> Ambient``

    Either ``r_board_to_amb_c_per_w`` or ``r_top_to_amb_c_per_w`` may be ``math.inf``
    to represent an adiabatic boundary, provided at least one branch is finite.
    """
    if not math.isfinite(power_w) or power_w < 0.0:
        raise ValueError(f"power_w must be finite and non-negative, got {power_w!r}.")
    if not math.isfinite(theta_jb_c_per_w) or theta_jb_c_per_w <= 0.0:
        raise ValueError(
            f"theta_jb_c_per_w must be finite and positive, got {theta_jb_c_per_w!r}."
        )
    if not math.isfinite(theta_jc_c_per_w) or theta_jc_c_per_w < 0.0:
        raise ValueError(
            f"theta_jc_c_per_w must be finite and non-negative, got {theta_jc_c_per_w!r}."
        )
    if math.isnan(r_board_to_amb_c_per_w) or r_board_to_amb_c_per_w <= 0.0:
        raise ValueError(
            f"r_board_to_amb_c_per_w must be positive (or +inf), got {r_board_to_amb_c_per_w!r}."
        )
    if math.isnan(r_top_to_amb_c_per_w) or r_top_to_amb_c_per_w < 0.0:
        raise ValueError(
            f"r_top_to_amb_c_per_w must be non-negative (or +inf), got {r_top_to_amb_c_per_w!r}."
        )
    if not math.isfinite(ambient_temp_c):
        raise ValueError(f"ambient_temp_c must be finite, got {ambient_temp_c!r}.")

    r_board_branch = theta_jb_c_per_w + r_board_to_amb_c_per_w
    r_top_branch = theta_jc_c_per_w + r_top_to_amb_c_per_w
    if r_top_branch <= 0.0:
        raise ValueError(
            "theta_jc_c_per_w + r_top_to_amb_c_per_w must be positive."
        )

    g_board = 0.0 if math.isinf(r_board_branch) else 1.0 / r_board_branch
    g_top = 0.0 if math.isinf(r_top_branch) else 1.0 / r_top_branch
    g_total = g_board + g_top
    if g_total <= 0.0:
        raise ValueError(
            "At least one of r_board_to_amb_c_per_w or r_top_to_amb_c_per_w must be finite."
        )

    r_eff_ja = 1.0 / g_total
    dt_j = power_w * r_eff_ja
    junction_temp_c = ambient_temp_c + dt_j

    heat_to_board_w = dt_j * g_board
    heat_to_top_w = dt_j * g_top
    heat_to_board_ratio = g_board / g_total

    if math.isinf(r_board_to_amb_c_per_w):
        board_temp_c = junction_temp_c
    else:
        board_temp_c = ambient_temp_c + heat_to_board_w * r_board_to_amb_c_per_w

    if math.isinf(r_top_to_amb_c_per_w):
        case_temp_c = junction_temp_c
    else:
        case_temp_c = ambient_temp_c + heat_to_top_w * r_top_to_amb_c_per_w

    return TwoResistorThermalResult(
        junction_temp_c=junction_temp_c,
        board_temp_c=board_temp_c,
        case_temp_c=case_temp_c,
        heat_to_board_w=heat_to_board_w,
        heat_to_top_w=heat_to_top_w,
        heat_to_board_ratio=heat_to_board_ratio,
        r_eff_ja_c_per_w=r_eff_ja,
    )
