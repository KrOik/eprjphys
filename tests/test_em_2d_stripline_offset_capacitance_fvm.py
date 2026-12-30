"""Tests for 2D FVM offset stripline electrostatic solver."""

from __future__ import annotations

from eprjphys.solvers.em_2d_stripline_offset_capacitance_fvm import (
    OffsetStriplineSpec,
    solve_offset_stripline_fvm,
)


def test_offset_stripline_duality_gauss_and_offset() -> None:
    res = solve_offset_stripline_fvm(OffsetStriplineSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_gauss_err"] < 1e-11
    assert res["duality_err"] < 1e-12
    assert res["z0_offset_ohm"] < res["z0_centered_ohm"]
    assert res["provenance"]["conservation"]["passed"] is True
