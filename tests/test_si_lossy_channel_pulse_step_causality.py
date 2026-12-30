"""Tests for minimum-phase dispersive channel causality & Parseval verifier."""

from __future__ import annotations

from eprjphys.solvers.si_lossy_channel_pulse_step_causality import (
    CausalChannelSpec,
    solve_causal_channel_parseval,
)


def test_causal_channel_parseval_and_precursor() -> None:
    res = solve_causal_channel_parseval(CausalChannelSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["parseval_err"] < 1e-12
    assert res["precursor_ratio"] < 1e-4
    assert res["provenance"]["conservation"]["passed"] is True
