"""Tests for 2D FVM grounded CPW electrostatic TEM solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_coplanar_waveguide_fvm_tem import (
    CpwgFvmSpec,
    solve_cpwg_fvm_tem,
)


def test_cpwg_fvm_tem_duality_gauss_and_gap() -> None:
    res = solve_cpwg_fvm_tem(CpwgFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_gauss_err"] < 1e-11
    assert res["duality_err"] < 1e-12
    assert res["z0_narrow_ohm"] < res["z0_wide_ohm"]
    assert res["provenance"]["conservation"]["passed"] is True
