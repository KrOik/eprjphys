"""Unit tests for 3D package-TIM-void-pressure contact FVM solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.step_tim_void_3d_fvm import (
    StepTimVoid3DSpec,
    solve_step_tim_void_3d_fvm,
)


def test_tim_void_3d_conservation_and_void_penalty() -> None:
    res = solve_step_tim_void_3d_fvm(StepTimVoid3DSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["flux_err_rel"] < 1e-12
    assert res["dt_void_penalty_k"] > 0.0
    assert res["t_peak_c"] > res["t_top_avg_c"]
    assert res["provenance"]["conservation"]["passed"] is True


def test_tim_void_3d_zero_void_1d_analytical_limit() -> None:
    res = solve_step_tim_void_3d_fvm(
        StepTimVoid3DSpec(void_area_fraction=0.0, uniform_1d_check=True)
    )
    assert res["flux_err_rel"] < 1e-12
    assert res["ana_1d_err_rel"] is not None and res["ana_1d_err_rel"] < 1e-12


def test_tim_void_3d_monotonicity() -> None:
    low_v = solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(void_area_fraction=0.05))
    high_v = solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(void_area_fraction=0.35))
    assert high_v["t_peak_c"] > low_v["t_peak_c"]

    low_p = solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(pressure_kpa=40.0))
    high_p = solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(pressure_kpa=250.0))
    assert high_p["t_peak_c"] < low_p["t_peak_c"]


def test_tim_void_3d_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(void_area_fraction=1.0))
    with pytest.raises(ValueError):
        solve_step_tim_void_3d_fvm(StepTimVoid3DSpec(pressure_kpa=0.0))
