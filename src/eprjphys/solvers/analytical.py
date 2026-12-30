"""Closed-form analytical benchmarks for copper traces, vias, and current capacity."""

from __future__ import annotations

import math
from dataclasses import dataclass

from eprjphys.core.units import (
    CU_ALPHA_20C,
    CU_MELTING_TEMP_C,
    CU_RHO_20C,
    CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
)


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


def _validate_onderdonk_common(
    area_m2: float,
    temp_initial_c: float,
    rho_cp_j_per_m3k: float,
) -> float:
    if not math.isfinite(area_m2) or area_m2 <= 0.0:
        raise ValueError(f"area_m2 must be finite and positive, got {area_m2!r}.")
    if not math.isfinite(temp_initial_c):
        raise ValueError(f"temp_initial_c must be finite, got {temp_initial_c!r}.")
    if not math.isfinite(rho_cp_j_per_m3k) or rho_cp_j_per_m3k <= 0.0:
        raise ValueError(f"rho_cp_j_per_m3k must be finite and positive, got {rho_cp_j_per_m3k!r}.")
    scale_0 = 1.0 + CU_ALPHA_20C * (temp_initial_c - 20.0)
    if scale_0 <= 0.0:
        raise ValueError(
            f"temp_initial_c={temp_initial_c!r} yields non-positive copper resistivity."
        )
    return scale_0


def onderdonk_action_integral_a2s(
    area_m2: float,
    temp_final_c: float,
    temp_initial_c: float = 25.0,
    *,
    rho_cp_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> float:
    """Exact adiabatic Onderdonk action integral I^2*t [A^2*s] to heat copper from T_0 to T_f.

    Integrates ``C_v * dT / dt = rho(T) * (I / A)^2`` with nonlinear resistivity
    ``rho(T) = CU_RHO_20C * (1 + CU_ALPHA_20C * (T - 20))``:

        I^2 * t = (C_v * A^2 / (rho_20 * alpha)) * ln((1 + alpha*(T_f - 20)) / (1 + alpha*(T_0 - 20)))
    """
    scale_0 = _validate_onderdonk_common(area_m2, temp_initial_c, rho_cp_j_per_m3k)
    if not math.isfinite(temp_final_c):
        raise ValueError(f"temp_final_c must be finite, got {temp_final_c!r}.")
    if temp_final_c < temp_initial_c:
        raise ValueError(
            f"temp_final_c ({temp_final_c}) must be >= temp_initial_c ({temp_initial_c})."
        )
    if temp_final_c == temp_initial_c:
        return 0.0
    scale_f = 1.0 + CU_ALPHA_20C * (temp_final_c - 20.0)
    prefactor = (rho_cp_j_per_m3k * area_m2 * area_m2) / (CU_RHO_20C * CU_ALPHA_20C)
    return float(prefactor * math.log(scale_f / scale_0))


def onderdonk_final_temp_c(
    area_m2: float,
    action_integral_a2s: float,
    temp_initial_c: float = 25.0,
    *,
    rho_cp_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> float:
    """Exact adiabatic final copper temperature [C] for an applied action integral I^2*t [A^2*s]."""
    scale_0 = _validate_onderdonk_common(area_m2, temp_initial_c, rho_cp_j_per_m3k)
    if not math.isfinite(action_integral_a2s) or action_integral_a2s < 0.0:
        raise ValueError(
            f"action_integral_a2s must be finite and non-negative, got {action_integral_a2s!r}."
        )
    if action_integral_a2s == 0.0:
        return float(temp_initial_c)
    exponent = (action_integral_a2s * CU_RHO_20C * CU_ALPHA_20C) / (
        rho_cp_j_per_m3k * area_m2 * area_m2
    )
    if exponent > 700.0:
        return math.inf
    return float(20.0 + (scale_0 * math.exp(exponent) - 1.0) / CU_ALPHA_20C)


def onderdonk_melting_current_a(
    area_m2: float,
    duration_s: float,
    temp_initial_c: float = 25.0,
    temp_melt_c: float = CU_MELTING_TEMP_C,
    *,
    rho_cp_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> float:
    """Adiabatic copper melting current I_melt(t) [A] for a rectangular pulse of duration t [s]."""
    if not math.isfinite(duration_s) or duration_s <= 0.0:
        raise ValueError(f"duration_s must be finite and positive, got {duration_s!r}.")
    i2t_melt = onderdonk_action_integral_a2s(
        area_m2=area_m2,
        temp_final_c=temp_melt_c,
        temp_initial_c=temp_initial_c,
        rho_cp_j_per_m3k=rho_cp_j_per_m3k,
    )
    return float(math.sqrt(i2t_melt / duration_s))


def onderdonk_time_to_temp_s(
    area_m2: float,
    current_a: float,
    temp_target_c: float,
    temp_initial_c: float = 25.0,
    *,
    rho_cp_j_per_m3k: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
) -> float:
    """Adiabatic time [s] for a constant current I [A] to heat copper from T_0 to T_target."""
    if not math.isfinite(current_a) or current_a <= 0.0:
        raise ValueError(f"current_a must be finite and positive, got {current_a!r}.")
    i2t_target = onderdonk_action_integral_a2s(
        area_m2=area_m2,
        temp_final_c=temp_target_c,
        temp_initial_c=temp_initial_c,
        rho_cp_j_per_m3k=rho_cp_j_per_m3k,
    )
    return float(i2t_target / (current_a * current_a))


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
