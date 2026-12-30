"""Tests for 2-tap TX FFE de-emphasis FIR equalization."""

from __future__ import annotations

from eprjphys.solvers.ibis_tx_deemphasis_preemphasis_eq import (
    TxDeemphasisSpec,
    solve_tx_deemphasis_ffe,
)


def test_tx_deemphasis_ffe_improves_eye_and_normalizes() -> None:
    res = solve_tx_deemphasis_ffe(TxDeemphasisSpec())
    assert res["model_basis"] == "analytical"
    assert res["confidence_level"] == "verified"
    assert res["l1_err"] < 1e-15
    assert res["dc_err"] < 1e-15
    assert res["eye_eq_mv"] > res["eye_raw_mv"]
    assert res["deemphasis_db"] < 0.0
    assert res["provenance"]["conservation"]["passed"] is True
