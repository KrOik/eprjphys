"""Unit tests for unstructured 2D P1 triangular Poisson FEM + AMR."""

from __future__ import annotations

import pytest

from eprjphys.solvers.fem_2d_tri_poisson_adaptive import (
    Fem2DAdaptiveSpec,
    solve_fem_2d_tri_adaptive,
)


def test_fem_2d_tri_p1_patch_test_exact() -> None:
    res = solve_fem_2d_tri_adaptive(Fem2DAdaptiveSpec(patch_test=True, n_amr_steps=1))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["err_final"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_fem_2d_tri_quadratic_convergence_and_amr() -> None:
    res = solve_fem_2d_tri_adaptive(Fem2DAdaptiveSpec(n_init=6, n_amr_steps=2))
    assert res["conv_order"] is not None and res["conv_order"] > 1.8
    assert res["errors_inf"][-1] < res["errors_inf"][0]
    assert res["dofs"][-1] > res["dofs"][0]
    assert res["provenance"]["conservation"]["passed"] is True


def test_fem_2d_tri_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_fem_2d_tri_adaptive(Fem2DAdaptiveSpec(n_init=1))
