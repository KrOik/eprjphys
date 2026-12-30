"""Tests for 2D resistive PDN plane local vs remote VRM sense."""

from __future__ import annotations

from eprjphys.solvers.pdn_vrm_sense_point_ir_drop import (
    VrmSenseIrSpec,
    solve_vrm_sense_ir_drop,
)


def test_vrm_sense_ir_drop_kcl_and_remote_regulation() -> None:
    res = solve_vrm_sense_ir_drop(VrmSenseIrSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["kcl_err_rel"] < 1e-12
    assert res["remote_reg_err_v"] < 1e-12
    assert res["ir_drop_mv"] > 0.0
    assert res["v_src_remote_v"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
