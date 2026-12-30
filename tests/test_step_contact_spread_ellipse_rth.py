"""Tests for semi-infinite half-space circular spreading resistance."""

from __future__ import annotations

from eprjphys.solvers.step_contact_spread_ellipse_rth import (
    HalfSpaceSpreadingSpec,
    solve_halfspace_spreading_rth,
)


def test_halfspace_spreading_scaling_and_ratio() -> None:
    res = solve_halfspace_spreading_rth(HalfSpaceSpreadingSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["scale_err"] < 1e-14
    assert res["ratio_err"] < 1e-14
    assert res["r_isoflux_avg_k_w"] > res["r_isothermal_k_w"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
