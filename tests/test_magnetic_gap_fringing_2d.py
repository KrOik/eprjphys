"""Tests for magnetic_gap_fringing_2d FVM solver (Wave 171)."""

import pytest

from eprjphys.solvers.magnetic_gap_fringing_2d import (
    MagGap2DSpec,
    solve_magnetic_gap_fringing_2d,
)


def test_ideal_1d_and_fringing_flux_conservation() -> None:
    id1 = solve_magnetic_gap_fringing_2d(MagGap2DSpec(ideal_1d_check=True))
    assert id1["confidence_level"] == "verified"
    assert id1["flux_err_rel"] < 1e-11
    assert id1["ideal_err"] is not None and id1["ideal_err"] < 1e-11

    fr = solve_magnetic_gap_fringing_2d(MagGap2DSpec(ideal_1d_check=False))
    assert fr["flux_err_rel"] < 1e-11
    assert fr["fringing_factor_num"] > 1.05
    assert fr["fringing_factor_mclyman"] > 1.05


def test_invalid_mag_gap_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_magnetic_gap_fringing_2d(MagGap2DSpec(gap_mm=20.0, window_height_mm=10.0))
