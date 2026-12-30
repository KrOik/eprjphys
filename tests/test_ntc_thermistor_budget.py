"""Tests for NTC thermistor divider linearization, self-heating & ADC budget."""

from __future__ import annotations

import pytest

from eprjphys.solvers.ntc_thermistor_budget import (
    NtcBudgetSpec,
    analyze_ntc_thermistor_budget,
)


def test_ntc_optimal_pullup_and_self_heat_closure() -> None:
    res = analyze_ntc_thermistor_budget(NtcBudgetSpec())
    assert res["divider_confidence"] == "verified"
    assert res["confidence_level"] == "screen_only"
    assert res["max_temp_balance_err_k"] < 1e-10
    assert 6000.0 < res["r_opt_ohm"] < 9000.0
    assert res["max_self_heat_k"] > 0.0
    assert res["max_total_err_k"] > res["max_self_heat_k"]


def test_ntc_sensitivity_matches_finite_difference() -> None:
    spec = NtcBudgetSpec(r_pullup_ohm=7500.0, dissipation_mw_k=1e6)  # negligible self-heating
    res = analyze_ntc_thermistor_budget(spec)
    row = res["sweep"][4]
    t_c = row["temp_c"]
    eps = 1e-3
    def v_at(tc: float) -> float:
        import math
        tk = tc + 273.15
        r = spec.r25_ohm * math.exp(spec.beta_k * (1.0 / tk - 1.0 / 298.15))
        return spec.v_supply_v * r / (spec.r_pullup_ohm + r)

    fd_mv_k = abs(v_at(t_c + eps) - v_at(t_c - eps)) / (2.0 * eps) * 1e3
    assert row["sens_mv_k"] == pytest.approx(fd_mv_k, rel=1e-5)


def test_ntc_invalid_inputs_raise() -> None:
    with pytest.raises(ValueError):
        analyze_ntc_thermistor_budget(NtcBudgetSpec(t_min_c=50.0, t_max_c=20.0))
    with pytest.raises(ValueError):
        analyze_ntc_thermistor_budget(NtcBudgetSpec(adc_bits=2))
