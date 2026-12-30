"""Tests for synchronous buck output ripple decomposition & load-step solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.buck_output_ripple_esr import (
    BuckRippleSpec,
    analyze_buck_output_ripple,
)


def test_buck_ripple_and_energy_overshoot_exact() -> None:
    res = analyze_buck_output_ripple(BuckRippleSpec())
    assert res["ripple_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["energy_balance_rel"] < 1e-12
    assert res["dv_total_pp_mv"] > res["dv_cap_mv"]
    assert res["v_over_mv"] > 0.0
    assert res["p_cap_w"] > 0.0


def test_buck_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_buck_output_ripple(BuckRippleSpec(v_in_v=3.0, v_out_v=3.3))
    with pytest.raises(ValueError):
        analyze_buck_output_ripple(BuckRippleSpec(c_out_uf=0.0))
