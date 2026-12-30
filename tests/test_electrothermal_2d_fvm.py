"""Tests for electrothermal_2d_fvm coupled nonlinear solver (Wave 153)."""

import pytest

from eprjphys.solvers.electrothermal_2d_fvm import (
    Electrothermal2DFvmSpec,
    solve_electrothermal_2d_fvm,
)


def test_straight_strip_analytical_match_and_conservation() -> None:
    res = solve_electrothermal_2d_fvm(Electrothermal2DFvmSpec(geometry="straight", nx=30, ny=12))
    assert res["confidence_level"] == "verified"
    assert res["i_err_rel"] < 1e-11
    assert res["energy_err_rel"] < 1e-11
    # 2D spatially resolved straight strip agrees with 0D mean model within 1 mK.
    assert res["ana_err_k"] is not None and res["ana_err_k"] < 1e-3


def test_neck_and_lbend_show_current_crowding() -> None:
    neck = solve_electrothermal_2d_fvm(Electrothermal2DFvmSpec(geometry="neck"))
    lbend = solve_electrothermal_2d_fvm(Electrothermal2DFvmSpec(geometry="l_bend"))
    assert neck["i_err_rel"] < 1e-11 and neck["energy_err_rel"] < 1e-11
    assert lbend["i_err_rel"] < 1e-11 and lbend["energy_err_rel"] < 1e-11
    assert neck["crowding_factor"] > 1.5
    assert lbend["crowding_factor"] > 1.2


def test_invalid_electrothermal_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_electrothermal_2d_fvm(Electrothermal2DFvmSpec(geometry="triangle"))  # type: ignore[arg-type]
