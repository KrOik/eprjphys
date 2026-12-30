"""Tests for 3D P1 tetrahedral FEM with consistent triangular-face Robin BC."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_fem_convection_robin_tet import (
    TetRobin3DSpec,
    solve_tet3d_consistent_robin,
)


def test_tet3d_consistent_robin_exact() -> None:
    res = solve_tet3d_consistent_robin(TetRobin3DSpec())
    assert res["max_t_err_k"] < 1e-11
    assert res["flux_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
