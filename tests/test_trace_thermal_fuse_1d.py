"""Tests for 1D nonlinear transient electro-thermal trace & fuse-link PDE solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.trace_thermal_fuse_1d import (
    TraceFuse1DSpec,
    simulate_trace_thermal_fuse_1d,
)


def test_adiabatic_tcr_exponential_matches_analytical() -> None:
    rho0 = 1.7241e-8
    alpha = 0.00393
    rho_cp = 8960.0 * 385.0
    w_mm, t_mm, current_a, dur_ms = 0.5, 0.035, 10.0, 5.0
    j_a_m2 = current_a / ((w_mm * 1e-3) * (t_mm * 1e-3))
    res = simulate_trace_thermal_fuse_1d(
        TraceFuse1DSpec(
            width_mm=w_mm,
            thickness_mm=t_mm,
            current_a=current_a,
            duration_ms=dur_ms,
            dt_ms=0.05,
            ambient_c=20.0,
            end_bc="adiabatic",
            h_sub_w_m2k=0.0,
            tcr_per_k=alpha,
            include_latent_heat=False,
        )
    )
    assert res["confidence_level"] == "verified"
    assert res["energy_balance_rel"] < 1e-8
    t_ref = 20.0 + (1.0 / alpha) * (
        math.exp(alpha * rho0 * (j_a_m2**2) * (dur_ms * 1e-3) / rho_cp) - 1.0
    )
    assert abs(res["peak_temp_c"] - t_ref) / (t_ref - 20.0) < 0.015


def test_steady_parabolic_profile_and_neck_melting() -> None:
    rho0 = 1.7241e-8
    k_cu = 385.0
    length_mm, w_mm, t_mm, current_a = 20.0, 0.5, 0.035, 2.0
    area_m2 = (w_mm * 1e-3) * (t_mm * 1e-3)
    q_vol = (current_a**2) * rho0 / (area_m2**2)
    dt_ref = q_vol * ((length_mm * 1e-3) ** 2) / (8.0 * k_cu)

    steady = simulate_trace_thermal_fuse_1d(
        TraceFuse1DSpec(
            length_mm=length_mm,
            width_mm=w_mm,
            thickness_mm=t_mm,
            current_a=current_a,
            duration_ms=5000.0,
            dt_ms=25.0,
            n_cells=40,
            ambient_c=20.0,
            end_bc="isothermal",
            h_sub_w_m2k=0.0,
            tcr_per_k=0.0,
            include_latent_heat=False,
        )
    )
    assert steady["energy_balance_rel"] < 1e-8
    assert abs((steady["peak_temp_c"] - 20.0) - dt_ref) / dt_ref < 0.005

    uniform = simulate_trace_thermal_fuse_1d(
        TraceFuse1DSpec(current_a=18.0, duration_ms=10.0, dt_ms=0.1, width_mm=0.6)
    )
    necked = simulate_trace_thermal_fuse_1d(
        TraceFuse1DSpec(
            current_a=18.0, duration_ms=10.0, dt_ms=0.1, width_mm=0.6, neck_width_mm=0.15
        )
    )
    assert necked["energy_balance_rel"] < 1e-8
    assert necked["peak_temp_c"] > uniform["peak_temp_c"]
    assert necked["melted"] is True and not uniform["melted"]

    with pytest.raises(ValueError):
        simulate_trace_thermal_fuse_1d(TraceFuse1DSpec(neck_width_mm=1.0, width_mm=0.5))
