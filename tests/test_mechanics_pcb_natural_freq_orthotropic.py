"""Tests for orthotropic rectangular PCB Kirchhoff-Navier plate modes."""

from __future__ import annotations

from eprjphys.solvers.mechanics_pcb_natural_freq_orthotropic import (
    OrthoPlateSpec,
    solve_orthotropic_pcb_modes,
)


def test_orthotropic_pcb_modes_isotropic_limit() -> None:
    res = solve_orthotropic_pcb_modes(OrthoPlateSpec())
    assert res["iso_err_rel"] < 1e-14
    assert 0.0 < res["f11_hz"] < min(res["f21_hz"], res["f12_hz"])
    assert res["provenance"]["conservation"]["passed"] is True
