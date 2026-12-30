"""Tests for 3D anisotropic FVM Crank-Nicolson transient thermal solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_transient_crank_nicolson_aniso import (
    AnisoCn3DSpec,
    solve_aniso_cn_3d,
)


def test_aniso_cn_3d_energy_and_second_order() -> None:
    res = solve_aniso_cn_3d(AnisoCn3DSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_energy_err_rel"] < 1e-12
    assert 1.85 <= res["p_time"] <= 2.15
    assert res["provenance"]["conservation"]["passed"] is True
