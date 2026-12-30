"""Tests for 3D Q1 hex anisotropic steady thermal FEM via SSOR-PCG."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_fem_steady_aniso_pcg import (
    AnisoHexPcgSpec,
    solve_aniso_hex_pcg_patch,
)


def test_aniso_hex_pcg_patch_exact_and_converged() -> None:
    res = solve_aniso_hex_pcg_patch(AnisoHexPcgSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["patch_err_k"] < 1e-11
    assert res["rel_residual"] <= 1e-12
    assert res["iterations"] > 0
    assert res["provenance"]["conservation"]["passed"] is True
