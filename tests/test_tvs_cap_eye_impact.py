"""Tests for tvs_cap_eye_impact solver (Wave 148)."""

import pytest

from eprjphys.solvers.tvs_cap_eye_impact import TvsEyeSpec, analyze_tvs_cap_eye_impact


def test_passivity_and_c_max_budget_closure() -> None:
    res = analyze_tvs_cap_eye_impact(TvsEyeSpec())
    assert res["max_pass_err"] < 1e-12
    assert res["abcd_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"

    at_lim = analyze_tvs_cap_eye_impact(TvsEyeSpec(c_tvs_pf=res["c_max_per_tvs_pf"]))
    assert abs(at_lim["il_nyq_db"] - 0.5) < 1e-9


def test_invalid_tvs_eye_spec_rejected() -> None:
    with pytest.raises(ValueError):
        analyze_tvs_cap_eye_impact(TvsEyeSpec(c_tvs_pf=0.0))
