"""Unit tests for 2D FVM conformal solder-mask impedance shift solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.pcb_solder_mask_er_fvm import (
    SolderMaskFvmSpec,
    solve_pcb_solder_mask_fvm,
)


def test_soldermask_fvm_conservation_and_compensation() -> None:
    res = solve_pcb_solder_mask_fvm(SolderMaskFvmSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["delta_z0_ohm"] < 0.0
    assert res["eps_eff_masked"] > res["eps_eff_bare"]
    assert res["delta_delay_ps_mm"] > 0.0
    assert res["gauss_err"] < 1e-10
    assert res["duality_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
    # Compensation moves Z0 closer to target (bare Z0 by default).
    assert abs(res["comp_residual_ohm"]) < abs(res["delta_z0_ohm"])


def test_soldermask_fvm_zero_thickness_identity() -> None:
    res = solve_pcb_solder_mask_fvm(SolderMaskFvmSpec(soldermask_thickness_mm=0.0))
    assert res["delta_z0_ohm"] == pytest.approx(0.0, abs=1e-12)
    assert res["delta_delay_ps_mm"] == pytest.approx(0.0, abs=1e-12)
    assert res["status"] == "pass"


def test_soldermask_fvm_thickness_monotonicity() -> None:
    thin = solve_pcb_solder_mask_fvm(SolderMaskFvmSpec(soldermask_thickness_mm=0.015))
    thick = solve_pcb_solder_mask_fvm(SolderMaskFvmSpec(soldermask_thickness_mm=0.050))
    assert thick["z0_masked_ohm"] < thin["z0_masked_ohm"]
    assert thick["eps_eff_masked"] > thin["eps_eff_masked"]


def test_soldermask_fvm_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        solve_pcb_solder_mask_fvm(SolderMaskFvmSpec(er_soldermask=0.5))
    with pytest.raises(ValueError):
        solve_pcb_solder_mask_fvm(SolderMaskFvmSpec(soldermask_thickness_mm=-0.01))
