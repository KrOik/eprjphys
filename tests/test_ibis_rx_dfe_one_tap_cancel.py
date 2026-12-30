"""Tests for 1-tap RX DFE post-cursor cancellation."""

from __future__ import annotations

from eprjphys.solvers.ibis_rx_dfe_one_tap_cancel import (
    RxDfeOneTapSpec,
    solve_rx_dfe_one_tap,
)


def test_rx_dfe_one_tap_exact_cancellation() -> None:
    res = solve_rx_dfe_one_tap(RxDfeOneTapSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["post1_residual_mv"] < 1e-15
    assert res["main_cursor_err_mv"] < 1e-15
    assert res["eye_dfe_mv"] > res["eye_raw_mv"]
    assert res["provenance"]["conservation"]["passed"] is True
