"""Tests for 2D P1 FEM Kelly edge-jump AMR solver."""

from __future__ import annotations

from eprjphys.solvers.fem_2d_amr_kelly_refinement import (
    AmrKelly2DSpec,
    solve_fem_2d_amr_kelly,
)


def test_fem_2d_amr_kelly_reduces_error() -> None:
    res = solve_fem_2d_amr_kelly(AmrKelly2DSpec())
    assert res["flux_res_rel"] < 1e-11
    assert res["err_final"] < res["err_init"]
    assert res["error_drop_ratio"] > 2.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
