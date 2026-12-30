"""Integration test for unified 4-engine SI signoff pipeline."""

from __future__ import annotations

from eprjphys.solvers.si_full_s4p_eye_signoff import run_si_full_s4p_eye_signoff


def test_si_full_s4p_eye_signoff_all_pass() -> None:
    res = run_si_full_s4p_eye_signoff()
    assert res["all_passed"] is True
    assert res["passivity_repaired"] is True
    assert res["causal_ok"] is True
    assert res["eye_gain_mv"] > 100.0
    assert res["mixed_mode_unitarity_err"] < 1e-12
    assert res["provenance"]["conservation"]["passed"] is True
