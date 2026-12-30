"""Unit tests for 3D Cartesian conductive FVM via GCI solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.via_3d_fem_conductance_convergence import (
    Via3DConductanceSpec,
    solve_via_3d_conductance_gci,
)


def test_via_3d_conductance_conservation() -> None:
    res = solve_via_3d_conductance_gci(Via3DConductanceSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_gauss_err"] < 1e-12
    assert res["r_fine_mohm"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True


def test_via_3d_conductance_1d_analytical_limit() -> None:
    res = solve_via_3d_conductance_gci(
        Via3DConductanceSpec(uniform_1d_check=True, n_base=4)
    )
    assert res["max_gauss_err"] < 1e-12
    assert res["ana_1d_err_rel"] is not None and res["ana_1d_err_rel"] < 1e-12


def test_via_3d_conductance_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_via_3d_conductance_gci(Via3DConductanceSpec(n_base=2))
    with pytest.raises(ValueError):
        solve_via_3d_conductance_gci(Via3DConductanceSpec(sigma_cu_s_m=0.0))
