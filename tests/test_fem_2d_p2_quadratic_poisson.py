"""Unit tests for 2D 6-node quadratic (P2) triangular FEM."""

from __future__ import annotations

import pytest

from eprjphys.solvers.fem_2d_p2_quadratic_poisson import (
    Fem2DP2Spec,
    solve_fem_2d_p2_quadratic,
)


def test_fem_2d_p2_quadratic_patch_test_exact() -> None:
    res = solve_fem_2d_p2_quadratic(Fem2DP2Spec(mesh_sizes=(2, 4), mode="patch_quadratic"))
    assert res["fine_err_inf"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_fem_2d_p2_cubic_convergence_sinusoidal() -> None:
    res = solve_fem_2d_p2_quadratic(Fem2DP2Spec(mesh_sizes=(4, 8, 16), mode="sinusoidal"))
    assert res["conv_order"] > 2.8
    assert res["errors_inf"][-1] < res["errors_inf"][0]
    assert res["provenance"]["conservation"]["passed"] is True


def test_fem_2d_p2_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="mesh_sizes"):
        solve_fem_2d_p2_quadratic(Fem2DP2Spec(mesh_sizes=(1,)))
    with pytest.raises(ValueError, match="Unsupported mode"):
        solve_fem_2d_p2_quadratic(Fem2DP2Spec(mode="bad"))
