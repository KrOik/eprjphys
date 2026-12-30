"""Tests for joint spatial+temporal Richardson/GCI convergence audit."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_spacetime_gci_audit import (
    SpacetimeGci2DSpec,
    solve_spacetime_gci_2d,
)


def test_spacetime_gci_2d_second_order_and_tight_gci() -> None:
    res = solve_spacetime_gci_2d(SpacetimeGci2DSpec())
    assert 1.85 < res["p_space"] < 2.2
    assert 1.85 < res["p_time"] < 2.2
    assert res["gci_space_pct"] < 1.0
    assert res["gci_time_pct"] < 1.0
    assert res["provenance"]["conservation"]["passed"] is True
