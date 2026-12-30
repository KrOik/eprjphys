"""Tests for 2-level geometric multigrid V(2,2) on 3D anisotropic thermal FVM."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_amg_coarse_grid_twolevel import (
    TwoLevelThermal3DSpec,
    solve_twolevel_mg_3d_thermal,
)


def test_twolevel_mg_3d_thermal_converges_rapidly() -> None:
    res = solve_twolevel_mg_3d_thermal(TwoLevelThermal3DSpec())
    assert res["final_res_rel"] <= 1e-12
    assert res["avg_contraction"] < 0.35
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
