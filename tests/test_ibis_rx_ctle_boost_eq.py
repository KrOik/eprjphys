"""Tests for 1-zero / 2-pole Rx CTLE transfer function verifier."""

from __future__ import annotations

from eprjphys.solvers.ibis_rx_ctle_boost_eq import CtleSpec, solve_rx_ctle_boost


def test_rx_ctle_boost_dc_and_stability() -> None:
    res = solve_rx_ctle_boost(CtleSpec())
    assert res["dc_err"] < 1e-15
    assert res["bibo_stable"] is True
    assert res["boost_db"] > 1.0
    assert res["provenance"]["conservation"]["passed"] is True
