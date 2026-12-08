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
