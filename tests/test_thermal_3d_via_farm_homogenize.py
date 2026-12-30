"""Tests for exposed-pad thermal via farm homogenization."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_via_farm_homogenize import (
    ThermalViaFarmSpec,
    solve_thermal_via_farm_homog,
)


def test_thermal_via_farm_homog_monotonic() -> None:
    res = solve_thermal_via_farm_homog(ThermalViaFarmSpec())
    assert res["monotone"] is True
    assert res["add_err"] < 1e-14
    assert res["r_th_0_k_w"] > res["r_th_9_k_w"] > res["r_th_25_k_w"]
    assert res["provenance"]["conservation"]["passed"] is True
