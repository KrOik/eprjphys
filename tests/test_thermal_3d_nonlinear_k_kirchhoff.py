"""Tests for nonlinear k(T) Kirchhoff transform vs Picard FVM thermal solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_nonlinear_k_kirchhoff import (
    KirchhoffNonlinearSpec,
    solve_kirchhoff_nonlinear_thermal,
)


def test_kirchhoff_nonlinear_thermal_matches_picard() -> None:
    res = solve_kirchhoff_nonlinear_thermal(KirchhoffNonlinearSpec())
    assert res["flux_err_rel"] < 1e-12
    assert res["max_t_err_k"] < 0.2
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
