"""Unit tests for true 3D orthotropic transient heat conduction FVM solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.thermal_3d_transient_fvm import (
    Thermal3DTransientSpec,
    solve_thermal_3d_transient_fvm,
)


def test_thermal_3d_transient_energy_conservation() -> None:
    res = solve_thermal_3d_transient_fvm(Thermal3DTransientSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["energy_err_rel"] < 1e-11
    assert 0.0 < res["zth_end_k_w"] <= res["zth_ss_k_w"] + 1e-9
    assert res["t_peak_end_c"] > 25.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_thermal_3d_transient_1d_analytical_limit() -> None:
    res = solve_thermal_3d_transient_fvm(
        Thermal3DTransientSpec(uniform_1d_check=True, nx=4, ny=4, nz_pcb=4, nz_tim=2)
    )
    assert res["energy_err_rel"] < 1e-11
    assert res["lat_spread_k"] is not None and res["lat_spread_k"] < 1e-11
    assert res["ana_1d_err_rel"] is not None and res["ana_1d_err_rel"] < 1e-10


def test_thermal_3d_transient_power_linearity() -> None:
    r1 = solve_thermal_3d_transient_fvm(Thermal3DTransientSpec(power_w=2.0, nx=4, ny=4, n_steps=10))
    r2 = solve_thermal_3d_transient_fvm(Thermal3DTransientSpec(power_w=6.0, nx=4, ny=4, n_steps=10))
    assert r1["zth_ss_k_w"] == pytest.approx(r2["zth_ss_k_w"], rel=1e-12)


def test_thermal_3d_transient_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_thermal_3d_transient_fvm(Thermal3DTransientSpec(power_w=0.0))
    with pytest.raises(ValueError):
        solve_thermal_3d_transient_fvm(Thermal3DTransientSpec(nx=1))
