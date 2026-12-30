"""Tests for 3D orthotropic half-space steady thermal Green's coupling matrix."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_steady_orthotropic_green_point import (
    OrthoGreenCouplingSpec,
    solve_ortho_green_coupling,
)


def test_ortho_green_coupling_symmetry_superposition_scaling() -> None:
    res = solve_ortho_green_coupling(OrthoGreenCouplingSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["sym_err"] < 1e-15
    assert res["sup_err"] < 1e-13
    assert res["scale_err"] < 1e-14
    assert res["provenance"]["conservation"]["passed"] is True
