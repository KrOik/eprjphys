"""Tests for 2D Peaceman-Rachford ADI transient heat PDE solver."""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_transient_adi_peaceman import (
    AdiPeaceman2DSpec,
    solve_adi_peaceman_2d,
)


def test_adi_peaceman_2d_accuracy_and_decay() -> None:
    res = solve_adi_peaceman_2d(AdiPeaceman2DSpec())
    assert res["max_err_rel"] < 0.005
    assert res["monotone_decay"] is True
    assert res["provenance"]["conservation"]["passed"] is True
