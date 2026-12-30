"""Tests for edge-coupled microstrip bandpass filter synthesis & ABCD cascade."""

from __future__ import annotations

import pytest

from eprjphys.solvers.microstrip_coupled_filter import (
    CoupledFilterSpec,
    synthesize_coupled_line_filter,
)


def test_chebyshev_lossless_passivity_and_rejection() -> None:
    res = synthesize_coupled_line_filter(
        CoupledFilterSpec(f0_ghz=2.45, fbw=0.10, order=3, ripple_db=0.1, alpha_db_per_m=0.0)
    )
    assert res["confidence_level"] == "verified"
    assert res["max_det_err"] < 1e-10
    assert res["max_pass_err"] < 1e-11
    assert res["s21_f0_db"] > -0.25
    assert res["stopband_rej_db"] > 20.0
    assert len(res["sections"]) == 4


def test_butterworth_order5_and_invalid_raises() -> None:
    res = synthesize_coupled_line_filter(
        CoupledFilterSpec(order=5, ripple_db=0.0, alpha_db_per_m=2.0)
    )
    assert res["confidence_level"] == "screen_only"
    assert len(res["sections"]) == 6
    assert res["stopband_rej_db"] > 35.0
    with pytest.raises(ValueError):
        synthesize_coupled_line_filter(CoupledFilterSpec(order=4))
    with pytest.raises(ValueError):
        synthesize_coupled_line_filter(CoupledFilterSpec(fbw=0.8))
