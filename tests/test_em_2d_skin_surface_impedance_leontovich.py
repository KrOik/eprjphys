"""Tests for Leontovich surface-impedance WR-90 TE_10 wall attenuation."""

from __future__ import annotations

from eprjphys.solvers.em_2d_skin_surface_impedance_leontovich import (
    LeontovichWr90Spec,
    solve_leontovich_wr90_attenuation,
)


def test_leontovich_wr90_matches_analytical() -> None:
    res = solve_leontovich_wr90_attenuation(LeontovichWr90Spec())
    assert res["rel_err"] < 1e-3
    assert res["identity_err"] < 1e-14
    assert res["alpha_num_db_m"] > 0.0
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
