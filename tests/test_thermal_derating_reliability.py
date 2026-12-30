"""Tests for Arrhenius, Black's Law, Norris-Landzberg, and electrolytic cap reliability models."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.thermal_derating_reliability import (
    arrhenius_acceleration_factor,
    blacks_law_em_life_ratio,
    electrolytic_cap_life_hours,
    evaluate_reliability_budget,
    norris_landzberg_acceleration_factor,
)


def test_identity_limits_and_monotonicity() -> None:
    assert math.isclose(arrhenius_acceleration_factor(100.0, 100.0), 1.0, abs_tol=1e-12)
    assert arrhenius_acceleration_factor(65.0, 125.0) > arrhenius_acceleration_factor(85.0, 125.0)

    assert math.isclose(blacks_law_em_life_ratio(200.0, 85.0, 200.0, 85.0), 1.0, abs_tol=1e-12)
    assert blacks_law_em_life_ratio(100.0, 75.0, 200.0, 105.0) > 4.0

    assert math.isclose(
        norris_landzberg_acceleration_factor(50.0, 85.0, 2.0, 50.0, 85.0, 2.0),
        1.0,
        abs_tol=1e-12,
    )
    assert norris_landzberg_acceleration_factor(30.0, 65.0, 1.0, 100.0, 125.0, 2.0) > 10.0

    # Exact 10 C rule: 20 C cooler gives 4x life.
    assert math.isclose(electrolytic_cap_life_hours(5000.0, 105.0, 85.0), 20000.0, abs_tol=1e-9)


def test_reliability_budget_identifies_limiting_mechanism() -> None:
    res = evaluate_reliability_budget(
        tj_use_c=65.0,
        cap_temp_c=105.0,
        cap_base_hours=3000.0,
        target_life_hours=40000.0,
    )
    assert res["limiting_mechanism"] == "electrolytic_cap"
    assert res["passed"] is False
    assert res["confidence_level"] == "screen_only"


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="t_use_c"):
        arrhenius_acceleration_factor(-300.0, 25.0)
    with pytest.raises(ValueError, match="j_use_a_mm2"):
        blacks_law_em_life_ratio(0.0, 50.0, 100.0, 85.0)
