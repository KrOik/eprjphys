"""Unit tests for 2D Kirchhoff rectangular PCB plate vibration modal solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.piezo_mlcc_plate_vibration_fem import (
    PcbVibrationModalSpec,
    solve_pcb_plate_vibration_modes,
)


def test_pcb_plate_vibration_navier_accuracy_and_orthogonality() -> None:
    res = solve_pcb_plate_vibration_modes(PcbVibrationModalSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert len(res["f_num_hz"]) == 5
    assert res["f_num_hz"] == sorted(res["f_num_hz"])
    assert res["max_err_pct"] < 1.0
    assert res["orth_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True


def test_pcb_plate_vibration_thickness_scaling() -> None:
    thin = solve_pcb_plate_vibration_modes(PcbVibrationModalSpec(thickness_mm=1.0))
    thick = solve_pcb_plate_vibration_modes(PcbVibrationModalSpec(thickness_mm=2.0))
    # For Kirchhoff plate, f_mn scales linearly with thickness h.
    ratio = thick["f_num_hz"][0] / thin["f_num_hz"][0]
    assert abs(ratio - 2.0) < 1e-6


def test_pcb_plate_vibration_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="positive"):
        solve_pcb_plate_vibration_modes(PcbVibrationModalSpec(length_a_mm=0.0))
    with pytest.raises(ValueError, match="material"):
        solve_pcb_plate_vibration_modes(PcbVibrationModalSpec(nu=0.5))
    with pytest.raises(ValueError, match="mesh"):
        solve_pcb_plate_vibration_modes(PcbVibrationModalSpec(nx=4))
