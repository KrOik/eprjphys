"""Tests for 10-node quadratic P2 tetrahedral 3D FEM thermal solver."""

from __future__ import annotations

from eprjphys.solvers.fem_3d_p2_tet_thermal import (
    TetP2ThermalSpec,
    solve_fem_3d_p2_tet_thermal,
)


def test_p2_tet_thermal_quadratic_patch_exact() -> None:
    res = solve_fem_3d_p2_tet_thermal(TetP2ThermalSpec())
    assert res["patch_err"] < 1e-12
    assert res["res_rel"] < 1e-12
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
