"""Tests for 2D anisotropic transient PCB heat-diffusion PDE solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.thermal_2d_transient_pde import (
    Thermal2DPdeSpec,
    Thermal2DSource,
    solve_thermal_2d_transient_pde,
)


def test_transient_pde_energy_ledger_exact() -> None:
    res = solve_thermal_2d_transient_pde(Thermal2DPdeSpec())
    assert res["confidence_level"] == "verified"
    assert res["energy_balance_rel"] < 1e-11
    assert res["t_peak_end_c"] > res["t_mean_end_c"] > 25.0
    assert res["t_steady_peak_c"] >= res["t_peak_end_c"]


def test_uniform_source_matches_0d_lumped_analytical() -> None:
    spec = Thermal2DPdeSpec(
        length_x_mm=80.0,
        width_y_mm=60.0,
        thickness_mm=1.6,
        t_end_s=20.0,
        n_steps=80,
        nx=8,
        ny=6,
        sources=(Thermal2DSource(0.0, 0.0, 80.0, 60.0, 5.0),),
    )
    res = solve_thermal_2d_transient_pde(spec)
    area = 0.08 * 0.06
    c_tot = 2200.0 * 900.0 * area * 0.0016
    g_tot = (12.0 + 8.0) * area
    dt_ss = 5.0 / g_tot
    dt_t = dt_ss * (1.0 - math.exp(-20.0 / (c_tot / g_tot)))
    assert res["t_steady_peak_c"] - 25.0 == pytest.approx(dt_ss, rel=1e-10)
    assert res["t_mean_end_c"] - 25.0 == pytest.approx(dt_t, rel=0.02)
    assert res["energy_balance_rel"] < 1e-11


def test_pulsed_turnoff_cools_and_invalid_raises() -> None:
    res = solve_thermal_2d_transient_pde(
        Thermal2DPdeSpec(
            t_end_s=40.0,
            n_steps=40,
            sources=(Thermal2DSource(30.0, 22.0, 14.0, 14.0, 6.0, 0.0, 10.0),),
        )
    )
    peak_at_10 = res["waveform"][10]["t_peak_c"]
    assert res["waveform"][-1]["t_peak_c"] < peak_at_10
    assert res["energy_balance_rel"] < 1e-11
    with pytest.raises(ValueError):
        solve_thermal_2d_transient_pde(Thermal2DPdeSpec(k_x_w_mk=0.0))
