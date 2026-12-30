"""Tests for 3D FVM silicon die self-heating with nonlinear k(T)."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_nonlinear_silicon_k_fvm import (
    SiliconDieNonlinearSpec,
    solve_silicon_die_nonlinear_fvm,
)


def test_silicon_die_nonlinear_k_penalty_and_flux() -> None:
    res = solve_silicon_die_nonlinear_fvm(SiliconDieNonlinearSpec())
    assert res["flux_err_rel"] < 1e-12
    assert res["nonlinear_penalty_k"] > 0.0
    assert res["t_max_nonlinear_c"] > res["t_max_const_c"]
    assert res["provenance"]["conservation"]["passed"] is True
