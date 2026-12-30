"""Unit tests for coupled fan P-Q curve + heatsink hydraulic & acoustic solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.pcb_acoustic_thermal_fan_curve import (
    FanHeatsinkCurveSpec,
    solve_fan_heatsink_operating_point,
)


def test_fan_heatsink_equilibrium_free_air_and_restriction() -> None:
    res = solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec())
    assert res["pressure_err_rel"] < 1e-12
    assert 0.0 < res["q_op_cfm"] < 18.0
    assert res["t_base_c"] > 25.0

    free = solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec(k_duct_pa_per_cfm2=0.0))
    assert math.isclose(free["q_op_cfm"], 18.0, rel_tol=1e-12)

    tight = solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec(k_duct_pa_per_cfm2=1.0))
    assert tight["q_op_cfm"] < res["q_op_cfm"]
    assert tight["r_sa_k_w"] > res["r_sa_k_w"]


def test_fan_heatsink_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec(p_shutoff_pa=0.0))
    with pytest.raises(ValueError, match="duty_frac"):
        solve_fan_heatsink_operating_point(FanHeatsinkCurveSpec(duty_frac=1.2))
