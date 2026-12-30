"""Tests for plate-fin heatsink thermal resistance & fin-count optimizer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.heatsink_fin_optimizer import (
    PlateFinHeatsinkSpec,
    evaluate_plate_fin_heatsink,
    optimize_fin_count,
)


def test_heatsink_energy_balance_and_forced_convection_trend() -> None:
    nat = evaluate_plate_fin_heatsink(
        PlateFinHeatsinkSpec(power_w=12.0, air_velocity_m_s=0.0, emissivity=0.85)
    )
    forced_lo = evaluate_plate_fin_heatsink(
        PlateFinHeatsinkSpec(power_w=12.0, air_velocity_m_s=1.0, emissivity=0.85)
    )
    forced_hi = evaluate_plate_fin_heatsink(
        PlateFinHeatsinkSpec(power_w=12.0, air_velocity_m_s=4.0, emissivity=0.85)
    )
    for res in (nat, forced_lo, forced_hi):
        assert res["converged"] is True
        assert res["confidence_level"] == "screen_only"
        assert res["q_balance_rel"] < 1e-8
        assert math.isclose(res["q_conv_w"] + res["q_rad_w"], 12.0, rel_tol=1e-8)
        assert math.isclose(
            res["r_sa_k_w"], res["r_base_k_w"] + res["r_conv_rad_k_w"], rel_tol=1e-12
        )

    assert forced_hi["r_sa_k_w"] < forced_lo["r_sa_k_w"] < nat["r_sa_k_w"]
    assert forced_hi["t_base_c"] < forced_lo["t_base_c"] < nat["t_base_c"]


def test_optimize_fin_count_finds_interior_natural_convection_optimum() -> None:
    spec = PlateFinHeatsinkSpec(
        base_length_mm=50.0,
        base_width_mm=50.0,
        fin_height_mm=25.0,
        fin_thickness_mm=1.5,
        power_w=10.0,
        air_velocity_m_s=0.0,
        emissivity=0.0,
    )
    opt = optimize_fin_count(spec, min_fins=3, max_fins=25, min_spacing_mm=1.0)
    assert opt["optimal_spacing_mm"] >= 1.0
    assert opt["confidence_level"] == "screen_only"
    assert len(opt["sweep"]) >= 10
    # Natural convection channel choking yields an interior optimum strictly better than endpoints
    r_first = opt["sweep"][0]["r_sa_k_w"]
    r_last = opt["sweep"][-1]["r_sa_k_w"]
    assert opt["optimal_r_sa_k_w"] < r_first
    assert opt["optimal_r_sa_k_w"] < r_last


def test_heatsink_radiation_and_validation() -> None:
    bare = evaluate_plate_fin_heatsink(PlateFinHeatsinkSpec(emissivity=0.0))
    anodized = evaluate_plate_fin_heatsink(PlateFinHeatsinkSpec(emissivity=0.85))
    assert anodized["q_rad_w"] > 0.0
    assert bare["q_rad_w"] == 0.0
    assert anodized["r_sa_k_w"] < bare["r_sa_k_w"]

    with pytest.raises(ValueError):
        evaluate_plate_fin_heatsink(PlateFinHeatsinkSpec(fin_count=40, fin_thickness_mm=2.0))


def test_heatsink_coupled_base_spreading_resistance() -> None:
    full = evaluate_plate_fin_heatsink(
        PlateFinHeatsinkSpec(
            base_length_mm=50.0,
            base_width_mm=50.0,
            base_thickness_mm=4.0,
            power_w=15.0,
            source_x_mm=50.0,
            source_y_mm=50.0,
        )
    )
    spot = evaluate_plate_fin_heatsink(
        PlateFinHeatsinkSpec(
            base_length_mm=50.0,
            base_width_mm=50.0,
            base_thickness_mm=4.0,
            power_w=15.0,
            source_x_mm=10.0,
            source_y_mm=10.0,
        )
    )
    assert full["r_spreading_avg_k_w"] < 1e-12
    assert spot["r_spreading_avg_k_w"] > 0.0
    assert spot["t_source_peak_c"] > spot["t_source_avg_c"] > full["t_source_avg_c"]
    assert math.isclose(
        spot["r_total_k_w"],
        spot["r_sa_k_w"] + spot["r_spreading_avg_k_w"],
        rel_tol=1e-12,
    )
