"""Fixed-point electro-thermal coupling with temperature-dependent copper resistivity."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.dc_ir import DcIrGridResult, solve_dc_ir_grid


def is_electro_thermal_diverging(
    raw_diffs: Sequence[float],
    peak_temps: Sequence[float],
) -> bool:
    """Detect three-step monotonic residual growth accompanied by rising peak temperature."""
    return (
        len(raw_diffs) >= 4
        and raw_diffs[-1] > raw_diffs[-2] * 1.02
        and raw_diffs[-2] > raw_diffs[-3] * 1.02
        and peak_temps[-1] > peak_temps[-2] > peak_temps[-3]
    )


@dataclass(slots=True)
class ElectroThermalResult:
    converged: bool
    iterations: int
    ambient_temp_c: float
    steady_temp_c: float
    temp_rise_c: float
    joule_power_w: float
    total_power_w: float
    final_ir_result: DcIrGridResult
    thermal_runaway_risk: bool = False
    feedback_gain: float = 0.0
    exceeded_safe_temp: bool = False


def solve_coupled_electro_thermal(
    copper_mask: np.ndarray,
    dx_m: float,
    dy_m: float,
    thickness_m: float,
    source_mask: np.ndarray,
    sink_mask: np.ndarray,
    current_a: float,
    r_theta_c_per_w: float,
    device_power_w: float = 0.0,
    ambient_temp_c: float = 25.0,
    v_source: float = 3.3,
    damping: float = 0.7,
    tol_c: float = 1.0e-3,
    max_iter: int = 30,
    max_safe_temp_c: float = 250.0,
) -> ElectroThermalResult:
    """Iterate DC IR-Drop and thermal balance until rho(T) and T converge."""
    if not math.isfinite(r_theta_c_per_w) or r_theta_c_per_w < 0:
        raise ValueError("Thermal resistance must be non-negative and finite.")
    if not math.isfinite(device_power_w) or device_power_w < 0:
        raise ValueError("device_power_w must be non-negative and finite.")
    if not (0.0 < damping <= 1.0):
        raise ValueError("damping must be in (0, 1].")
    if not math.isfinite(tol_c) or tol_c <= 0.0:
        raise ValueError("tol_c must be positive and finite.")
    if max_iter <= 0:
        raise ValueError("max_iter must be positive.")
    if not math.isfinite(ambient_temp_c):
        raise ValueError("ambient_temp_c must be finite.")

    temp_c = float(ambient_temp_c)
    last_ir: DcIrGridResult | None = None
    feedback_gain = 0.0
    raw_diffs: list[float] = []
    peak_temps: list[float] = []

    for step in range(1, max_iter + 1):
        ir_res = solve_dc_ir_grid(
            copper_mask=copper_mask,
            dx_m=dx_m,
            dy_m=dy_m,
            thickness_m=thickness_m,
            source_mask=source_mask,
            sink_mask=sink_mask,
            current_a=current_a,
            temp_c=temp_c,
            v_source=v_source,
        )
        last_ir = ir_res
        if step == 1:
            temp_scale = 1.0 + CU_ALPHA_20C * (temp_c - 20.0)
            r_0_ohm = (
                ir_res.effective_resistance_ohm / temp_scale
                if math.isfinite(temp_scale) and temp_scale > 0.0
                else float("inf")
            )
            feedback_gain = r_theta_c_per_w * (current_a**2) * r_0_ohm * CU_ALPHA_20C

        total_p = ir_res.joule_power_w + max(device_power_w, 0.0)
        next_temp = ambient_temp_c + r_theta_c_per_w * total_p
        raw_diff = abs(next_temp - temp_c)
        raw_diffs.append(raw_diff)
        peak_temps.append(next_temp)

        diverging = is_electro_thermal_diverging(raw_diffs, peak_temps)
        if not math.isfinite(feedback_gain) or feedback_gain >= 1.0 or not math.isfinite(next_temp) or diverging:
            return ElectroThermalResult(
                converged=False,
                iterations=step,
                ambient_temp_c=ambient_temp_c,
                steady_temp_c=next_temp,
                temp_rise_c=next_temp - ambient_temp_c,
                joule_power_w=ir_res.joule_power_w,
                total_power_w=total_p,
                final_ir_result=ir_res,
                thermal_runaway_risk=True,
                feedback_gain=feedback_gain,
                exceeded_safe_temp=bool(math.isfinite(next_temp) and next_temp > max_safe_temp_c),
            )

        if next_temp > max_safe_temp_c:
            return ElectroThermalResult(
                converged=False,
                iterations=step,
                ambient_temp_c=ambient_temp_c,
                steady_temp_c=next_temp,
                temp_rise_c=next_temp - ambient_temp_c,
                joule_power_w=ir_res.joule_power_w,
                total_power_w=total_p,
                final_ir_result=ir_res,
                thermal_runaway_risk=False,
                feedback_gain=feedback_gain,
                exceeded_safe_temp=True,
            )

        if raw_diff <= tol_c:
            synced_ir = (
                ir_res
                if next_temp == temp_c
                else solve_dc_ir_grid(
                    copper_mask=copper_mask,
                    dx_m=dx_m,
                    dy_m=dy_m,
                    thickness_m=thickness_m,
                    source_mask=source_mask,
                    sink_mask=sink_mask,
                    current_a=current_a,
                    temp_c=next_temp,
                    v_source=v_source,
                )
            )
            synced_total_p = synced_ir.joule_power_w + max(device_power_w, 0.0)
            return ElectroThermalResult(
                converged=True,
                iterations=step,
                ambient_temp_c=ambient_temp_c,
                steady_temp_c=next_temp,
                temp_rise_c=next_temp - ambient_temp_c,
                joule_power_w=synced_ir.joule_power_w,
                total_power_w=synced_total_p,
                final_ir_result=synced_ir,
                thermal_runaway_risk=False,
                feedback_gain=feedback_gain,
                exceeded_safe_temp=False,
            )
        temp_c = next_temp if step == 1 else damping * next_temp + (1.0 - damping) * temp_c

    assert last_ir is not None
    total_p = last_ir.joule_power_w + max(device_power_w, 0.0)
    return ElectroThermalResult(
        converged=False,
        iterations=max_iter,
        ambient_temp_c=ambient_temp_c,
        steady_temp_c=temp_c,
        temp_rise_c=temp_c - ambient_temp_c,
        joule_power_w=last_ir.joule_power_w,
        total_power_w=total_p,
        final_ir_result=last_ir,
        thermal_runaway_risk=False,
        feedback_gain=feedback_gain,
        exceeded_safe_temp=False,
    )
