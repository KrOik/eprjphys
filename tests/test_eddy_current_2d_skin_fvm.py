"""Tests for eddy_current_2d_skin_fvm solver (Wave 157)."""

import pytest

from eprjphys.solvers.eddy_current_2d_skin_fvm import (
    EddySkin2DSpec,
    solve_eddy_current_2d_skin,
)


def test_dc_limit_and_power_conservation() -> None:
    dc = solve_eddy_current_2d_skin(EddySkin2DSpec(freq_khz=0.0))
    assert dc["confidence_level"] == "verified"
    assert dc["power_err_rel"] < 1e-12
    assert abs(dc["fr_ratio"] - 1.0) < 1e-10
    assert abs(dc["crowding_ratio"] - 1.0) < 1e-10


def test_hf_skin_and_proximity_raise_ac_resistance() -> None:
    opp = solve_eddy_current_2d_skin(EddySkin2DSpec(freq_khz=5000.0, mode="opposite"))
    same = solve_eddy_current_2d_skin(EddySkin2DSpec(freq_khz=5000.0, mode="same"))
    assert opp["power_err_rel"] < 1e-12 and same["power_err_rel"] < 1e-12
    assert opp["fr_ratio"] > 1.2
    assert opp["l_loop_nh_m"] is not None and opp["l_loop_nh_m"] > 0.0


def test_invalid_eddy_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_eddy_current_2d_skin(EddySkin2DSpec(mode="bad"))  # type: ignore[arg-type]
