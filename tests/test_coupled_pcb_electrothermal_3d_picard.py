"""Unit tests for 3D steady coupled electro-thermal Picard FVM solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.coupled_pcb_electrothermal_3d_picard import (
    ElectroThermal3DSpec,
    solve_electrothermal_3d_picard,
)


def test_electrothermal_3d_picard_conservation() -> None:
    res = solve_electrothermal_3d_picard(ElectroThermal3DSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["i_err"] < 1e-12
    assert res["e_err"] < 1e-11
    assert res["t_peak_c"] > 25.0
    assert res["iterations"] >= 2
    assert res["provenance"]["conservation"]["passed"] is True


def test_electrothermal_3d_zero_drive_isothermal() -> None:
    res = solve_electrothermal_3d_picard(ElectroThermal3DSpec(v_drop_v=0.0))
    assert res["t_peak_c"] == pytest.approx(25.0, abs=1e-12)
    assert res["power_joule_w"] == pytest.approx(0.0, abs=1e-15)


def test_electrothermal_3d_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_electrothermal_3d_picard(ElectroThermal3DSpec(v_drop_v=-0.1))
    with pytest.raises(ValueError):
        solve_electrothermal_3d_picard(ElectroThermal3DSpec(nx=1))
