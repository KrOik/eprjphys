"""Tests for multi-layer TIM thermal stack & Lee-Song-Au-Moran spreading resistance."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.thermal_interface_stack import (
    ThermalLayer,
    evaluate_thermal_interface_stack,
    lee_spreading_resistance_k_w,
    sweep_airflow_velocity,
)


def test_spreading_zero_when_equal_area_and_positive_when_smaller() -> None:
    assert lee_spreading_resistance_k_w(100.0, 100.0, 3.0, 200.0, 40.0) == 0.0
    r_sp = lee_spreading_resistance_k_w(25.0, 2500.0, 3.0, 200.0, 40.0)
    assert r_sp > 0.0


def test_stack_breakdown_sums_to_100_and_voiding_increases_resistance() -> None:
    clean = [
        ThermalLayer("die_attach", 0.05, 2.0, 25.0),
        ThermalLayer("solder", 0.05, 50.0, 36.0, void_fraction=0.0),
        ThermalLayer("tim_pad", 0.50, 3.0, 100.0, contact_r_m2k_w=2.0e-5),
    ]
    voided = [
        clean[0],
        ThermalLayer("solder", 0.05, 50.0, 36.0, void_fraction=0.30),
        clean[2],
    ]
    r_clean = evaluate_thermal_interface_stack(clean, power_w=10.0)
    r_void = evaluate_thermal_interface_stack(voided, power_w=10.0)
    assert math.isclose(
        sum(row["share_pct"] for row in r_clean["breakdown"]), 100.0, abs_tol=1e-9
    )
    assert r_void["r_total_k_w"] > r_clean["r_total_k_w"]
    assert r_void["t_junction_c"] > r_clean["t_junction_c"]

    sw = sweep_airflow_velocity(clean, power_w=10.0)
    assert sw["sweep"][-1]["t_junction_c"] < sw["sweep"][0]["t_junction_c"]


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="void_fraction"):
        ThermalLayer("bad", 0.1, 1.0, 10.0, void_fraction=0.95)
    with pytest.raises(ValueError, match="non-empty"):
        evaluate_thermal_interface_stack([], power_w=5.0)
