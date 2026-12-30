"""Tests for 3D parallel via-stitch array DC resistance & current sharing."""

from __future__ import annotations

from eprjphys.solvers.conductive_3d_via_stitch_dc_resistance import (
    ViaStitchDcSpec,
    solve_via_stitch_dc_resistance,
)


def test_via_stitch_dc_kcl_power_and_crowding() -> None:
    res = solve_via_stitch_dc_resistance(ViaStitchDcSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["kcl_asym_rel"] < 1e-13
    assert res["uni_err_rel"] < 1e-14
    assert res["power_err_rel"] < 1e-13
    assert res["r_asym_mohm"] > res["r_uni_mohm"]
    assert res["crowding_ratio"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
