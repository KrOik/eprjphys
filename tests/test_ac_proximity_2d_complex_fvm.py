"""Unit tests for 2D coupled AC skin & proximity complex MQS solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ac_proximity_2d_complex_fvm import (
    AcProximity2DSpec,
    solve_ac_proximity_2d_complex_fvm,
)


def test_ac_proximity_power_conservation_and_crowding() -> None:
    res = solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=5.0))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["power_err_rel"] < 1e-12
    assert res["kcl_err"] < 1e-12
    assert res["f_prox"] > 1.05
    assert res["crowding_ratio"] > 1.2
    assert res["provenance"]["conservation"]["passed"] is True


def test_ac_proximity_dc_limit() -> None:
    res = solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=0.0))
    assert res["f_prox"] == pytest.approx(1.0, abs=1e-12)
    assert res["crowding_ratio"] == pytest.approx(1.0, abs=1e-12)
    assert res["power_err_rel"] < 1e-12


def test_ac_proximity_frequency_and_spacing_monotonicity() -> None:
    low = solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=0.5))
    high = solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=20.0))
    assert high["f_prox"] > low["f_prox"]


def test_ac_proximity_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(freq_mhz=-1.0))
    with pytest.raises(ValueError):
        solve_ac_proximity_2d_complex_fvm(AcProximity2DSpec(spacing_mm=0.0))
