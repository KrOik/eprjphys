"""Tests for 1D Robin slab Sturm-Liouville vs lumped Biot validity audit."""

from __future__ import annotations

from eprjphys.solvers.thermal_2d_biot_lumped_validity import (
    BiotValiditySpec,
    solve_biot_lumped_validity,
)


def test_biot_lumped_validity_transition() -> None:
    res = solve_biot_lumped_validity(BiotValiditySpec())
    assert res["max_root_err"] < 1e-12
    assert res["err_low_biot_pct"] < 2.0
    assert res["err_high_biot_pct"] > 15.0
    assert res["provenance"]["conservation"]["passed"] is True
