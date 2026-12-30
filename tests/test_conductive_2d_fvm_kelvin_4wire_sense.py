"""Tests for 2D FVM copper shunt 2-wire vs 4-wire Kelvin sense."""

from __future__ import annotations

from eprjphys.solvers.conductive_2d_fvm_kelvin_4wire_sense import (
    KelvinShuntFvmSpec,
    solve_kelvin_4wire_shunt_fvm,
)


def test_kelvin_4wire_shunt_isolates_resistance() -> None:
    res = solve_kelvin_4wire_shunt_fvm(KelvinShuntFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["kcl_err_rel"] < 1e-12
    assert res["kelvin_err_rel"] < 1e-12
    assert res["r_2wire_mohm"] > res["r_kelvin_mohm"]
    assert res["provenance"]["conservation"]["passed"] is True
