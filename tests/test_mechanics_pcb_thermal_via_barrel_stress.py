"""Tests for PTH copper via barrel axial Z-CTE thermal stress model."""

from __future__ import annotations

from eprjphys.solvers.mechanics_pcb_thermal_via_barrel_stress import (
    ViaBarrelStressSpec,
    solve_via_barrel_z_stress,
)


def test_via_barrel_z_stress_equilibrium() -> None:
    res = solve_via_barrel_z_stress(ViaBarrelStressSpec())
    assert res["force_bal_err"] < 1e-14
    assert res["sigma_cu_mpa"] > 0.0
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
