"""Tests for Huray snowball vs Hammerstad-Jensen copper roughness factors."""

from __future__ import annotations

from eprjphys.solvers.em_2d_microstrip_roughness_snowball import (
    CopperRoughnessSpec,
    solve_copper_roughness_models,
)


def test_copper_roughness_smooth_limit_and_monotonic() -> None:
    res = solve_copper_roughness_models(CopperRoughnessSpec())
    assert res["smooth_err"] == 0.0
    assert 1.0 < res["k_huray_1g"] < res["k_huray_10g"]
    assert res["k_hj_10g"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
