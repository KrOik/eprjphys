"""Tests for 1D convection-diffusion Peclet stability comparison."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_fvm_convection_conjugate_peclet import (
    PecletConvDiffSpec,
    solve_peclet_conv_diff,
)


def test_peclet_upwind_monotone_vs_central_oscillation() -> None:
    res = solve_peclet_conv_diff(PecletConvDiffSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["pe_cell"] > 2.0
    assert res["upwind_monotone"] is True
    assert res["central_oscillates"] is True
    assert res["max_res"] < 1e-13
    assert res["provenance"]["conservation"]["passed"] is True
