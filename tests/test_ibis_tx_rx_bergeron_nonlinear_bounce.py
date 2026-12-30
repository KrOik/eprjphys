"""Tests for nonlinear Bergeron bounce diagram with RX ESD clamp."""

from __future__ import annotations

from eprjphys.solvers.ibis_tx_rx_bergeron_nonlinear_bounce import (
    BergeronClampSpec,
    solve_bergeron_clamp_bounce,
)


def test_bergeron_clamp_bounce_kcl_and_suppression() -> None:
    res = solve_bergeron_clamp_bounce(BergeronClampSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["max_kcl_err_a"] < 1e-13
    assert res["match_err_v"] < 1e-14
    assert res["v_peak_clamped_v"] < res["v_peak_open_v"]
    assert res["provenance"]["conservation"]["passed"] is True
