"""Tests for 2D FVM copper bend current crowding (sharp 90 vs 45 miter)."""

from __future__ import annotations

from eprjphys.solvers.conductive_2d_current_crowding_corner import (
    CopperBendSpec,
    solve_copper_bend_crowding,
)


def test_copper_bend_miter_relieves_crowding_and_conserves_kcl() -> None:
    res = solve_copper_bend_crowding(CopperBendSpec())
    assert res["max_kcl_err"] < 1e-12
    assert res["crowding_miter"] < res["crowding_sharp"]
    assert res["r_miter_mohm"] < res["r_sharp_mohm"]
    assert res["provenance"]["conservation"]["passed"] is True
