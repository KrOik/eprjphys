"""Tests for 3D Q1 hexahedral FEM L-stable BDF2 transient heat solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_transient_bdf2_hex import (
    HexBdf2Spec,
    solve_q1_hex_bdf2_transient,
)


def test_q1_hex_bdf2_exact_ramp_and_energy() -> None:
    res = solve_q1_hex_bdf2_transient(HexBdf2Spec())
    assert res["ramp_err_rel"] < 1e-12
    assert res["energy_err_rel"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
