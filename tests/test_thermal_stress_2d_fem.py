"""Tests for thermal_stress_2d_fem Q1 elasticity solver (Wave 159)."""

import pytest

from eprjphys.solvers.thermal_stress_2d_fem import (
    ThermoMech2DSpec,
    solve_thermal_stress_2d_fem,
)


def test_homogeneous_free_thermal_expansion_is_stress_free() -> None:
    res = solve_thermal_stress_2d_fem(ThermoMech2DSpec(homogeneous_check=True))
    assert res["confidence_level"] == "verified"
    assert res["max_strain_err"] < 1e-12
    assert res["free_exp_rel_err"] < 1e-11
    assert abs(res["tip_deflection_um"]) < 1e-9


def test_bimaterial_cu_fr4_develops_warpage_and_shear() -> None:
    res = solve_thermal_stress_2d_fem(ThermoMech2DSpec(homogeneous_check=False))
    assert res["max_von_mises_mpa"] > 5.0
    assert res["max_shear_mpa"] > 0.5
    assert abs(res["tip_deflection_um"]) > 1.0


def test_invalid_thermo_mech_spec_rejected() -> None:
    with pytest.raises(ValueError):
        solve_thermal_stress_2d_fem(ThermoMech2DSpec(nx=2))
