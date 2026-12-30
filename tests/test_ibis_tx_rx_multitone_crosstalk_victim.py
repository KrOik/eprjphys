"""Tests for multi-aggressor power-sum crosstalk superposition."""

from __future__ import annotations

from eprjphys.solvers.ibis_tx_rx_multitone_crosstalk_victim import (
    MultiAggressorXtSpec,
    solve_multi_aggressor_crosstalk,
)


def test_multi_aggressor_crosstalk_bounds_and_superposition() -> None:
    res = solve_multi_aggressor_crosstalk(MultiAggressorXtSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["sup_err"] < 1e-14
    assert res["bound_ok"] is True
    assert res["v_wc_mv"] >= res["v_rms_mv"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
