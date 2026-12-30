"""Tests for 3D FVM mixed-BC steady thermal solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_steady_robin_dirichlet_mixed_fvm import (
    MixedBc3DFvmSpec,
    solve_mixed_bc_3d_fvm,
)


def test_mixed_bc_3d_fvm_1d_limit_and_energy() -> None:
    res = solve_mixed_bc_3d_fvm(MixedBc3DFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["err_1d_k"] < 1e-11
    assert res["max_energy_err_rel"] < 1e-12
    assert res["t_localized_c"] > res["t_uniform_c"]
    assert res["provenance"]["conservation"]["passed"] is True
