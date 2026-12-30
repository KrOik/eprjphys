"""Tests for Rayleigh integral far-field acoustic radiation from PCB modes."""

from __future__ import annotations

from eprjphys.solvers.acoustic_pcb_radiation_rayleigh import (
    RayleighPcbSpec,
    solve_rayleigh_pcb_radiation,
)


def test_rayleigh_pcb_radiation_symmetry_and_decay() -> None:
    res = solve_rayleigh_pcb_radiation(RayleighPcbSpec())
    assert res["anti_mode_on_axis_pa"] < 1e-14
    assert res["far_field_drop_err_db"] < 0.05
    assert res["spl_db"] > 0.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
