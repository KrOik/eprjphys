"""Tests for transient pulsed copper neck heating with melting enthalpy."""

from __future__ import annotations

from eprjphys.solvers.copper_pulse_2d_fusing_melting_fvm import (
    CopperPulseNeckMeltSpec,
    solve_copper_pulse_neck_melt,
)


def test_copper_pulse_neck_melt_enthalpy_and_hotspot() -> None:
    res = solve_copper_pulse_neck_melt(CopperPulseNeckMeltSpec())
    assert res["energy_err_rel"] < 1e-12
    assert res["peak_at_neck"] is True
    assert res["t_peak_c"] > res["t_end_edge_c"]
    assert res["provenance"]["conservation"]["passed"] is True
