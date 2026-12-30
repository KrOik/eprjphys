"""Tests for nonlinear IBIS driver + package R-L-C parasitic simulation."""

from __future__ import annotations

from eprjphys.solvers.ibis_pkg_rlc_lossy_channel import (
    IbisPkgRlcSpec,
    solve_ibis_pkg_rlc_channel,
)


def test_ibis_pkg_rlc_kcl_and_ringing() -> None:
    res = solve_ibis_pkg_rlc_channel(IbisPkgRlcSpec())
    assert res["max_kcl_err_a"] < 1e-12
    assert res["overshoot_pkg_pct"] >= res["overshoot_ideal_pct"]
    assert res["v_final_v"] > 0.5
    assert res["confidence_level"] == "verified"
    assert res["provenance"]["conservation"]["passed"] is True
