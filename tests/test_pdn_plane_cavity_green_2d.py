"""Tests for 2D rectangular power-ground plane cavity modal Green's function."""

from __future__ import annotations

from eprjphys.solvers.pdn_plane_cavity_green_2d import (
    PlaneCavityGreenSpec,
    solve_pdn_plane_cavity_green,
)


def test_plane_cavity_green_passive_and_reciprocal() -> None:
    res = solve_pdn_plane_cavity_green(PlaneCavityGreenSpec())
    assert res["passive"] is True
    assert res["max_recip_err"] < 1e-14
    assert res["max_abs_z11_ohm"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
