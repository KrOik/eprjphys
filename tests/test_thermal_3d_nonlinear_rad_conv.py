"""Unit tests for 3D nonlinear radiation + natural convection + k(T) FVM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_nonlinear_rad_conv import (
    Thermal3DNonlinearSpec,
    solve_thermal_3d_nonlinear,
)


def test_thermal_3d_nonlinear_energy_balance_and_rad_share() -> None:
    res = solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["res_inf_w"] < 1e-10
    assert res["energy_err_rel"] < 1e-12
    assert res["rad_share_pct"] > 5.0
    assert res["p_conv_w"] + res["p_rad_w"] == pytest.approx(3.5, rel=1e-12)
    assert res["provenance"]["conservation"]["passed"] is True


def test_thermal_3d_nonlinear_zero_power_isothermal() -> None:
    res = solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec(power_w=0.0))
    assert res["t_peak_c"] == pytest.approx(25.0, abs=1e-12)
    assert res["p_conv_w"] == pytest.approx(0.0, abs=1e-15)
    assert res["p_rad_w"] == pytest.approx(0.0, abs=1e-15)


def test_thermal_3d_nonlinear_emissivity_monotonicity() -> None:
    low = solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec(emissivity=0.05))
    high = solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec(emissivity=0.95))
    assert high["t_peak_c"] < low["t_peak_c"]
    assert high["rad_share_pct"] > low["rad_share_pct"]


def test_thermal_3d_nonlinear_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_thermal_3d_nonlinear(
            Thermal3DNonlinearSpec(h_base_w_m2k=0.0, c_nat_w_m2k125=0.0, emissivity=0.0)
        )
    with pytest.raises(ValueError):
        solve_thermal_3d_nonlinear(Thermal3DNonlinearSpec(emissivity=1.5))
