"""Independent benchmarks for 3D cylindrical electro-thermal FEM (steady + pulse)."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.copper_pulse import adiabatic_rise
from eprjphys.solvers.multiphysics_core import copper_conductivity
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    solve_multilayer_via,
    solve_multilayer_via_pulse_3d,
)


def _make_2layer_via() -> MultilayerViaSection:
    s_cu = copper_conductivity(20.0)
    return MultilayerViaSection(
        drill_mm=0.3,
        plating_mm=0.025,
        pad_mm=0.6,
        barrel_s_m=s_cu,
        layers=(
            ViaLayerConfig(
                name="Top",
                thickness_mm=0.035,
                foil_s_m=s_cu,
                full_plane=True,
            ),
            ViaLayerConfig(
                name="Bottom",
                thickness_mm=0.035,
                foil_s_m=s_cu,
                full_plane=True,
            ),
        ),
        dielectric_gaps_mm=(1.2,),
    )


def test_via_steady_fem_3d_self_heating_and_conservation():
    sec = _make_2layer_via()
    cold = solve_multilayer_via(sec, refinement=2, current_a=2.0, coupled_thermal=False)
    net = solve_multilayer_via(
        sec, refinement=2, current_a=2.0, coupled_thermal=True, thermal_model="network",
        ambient_temp_c=25.0, h_conv_w_per_m2k=15.0, thermal_outer_radius_mm=8.0,
    )
    fem = solve_multilayer_via(
        sec, refinement=2, current_a=2.0, coupled_thermal=True, thermal_model="fem_3d",
        ambient_temp_c=25.0, h_conv_w_per_m2k=15.0, thermal_outer_radius_mm=8.0,
    )
    assert fem["thermal_model"] == "fem_3d"
    assert fem["hot_resistance_ohm"] > cold["resistance_ohm"]
    assert fem["peak_via_temp_c"] > 25.0
    assert fem["thermal"]["thermal_balance_rel"] < 1e-6
    assert fem["provenance"]["conservation"]["passed"] is True
    # 3D Q1 thermal FEM and reduced radial network should show consistent self-heating order.
    assert abs(fem["delta_t_via_k"] - net["delta_t_via_k"]) / max(net["delta_t_via_k"], 0.1) < 0.5


def test_via_pulse_3d_adiabatic_matches_exact_ode():
    """Hollow shell with adiabatic_bc=True must match analytical adiabatic_rise(J, t, T0)."""
    sec = _make_2layer_via()
    r_outer = sec.drill_mm / 2.0
    r_inner = r_outer - sec.plating_mm
    area_mm2 = math.pi * (r_outer**2 - r_inner**2)
    current_a = 12.0
    j_a_mm2 = current_a / area_mm2
    dur_ms = 0.05  # 50 us high-current pulse: well inside copper TCR domain
    ref_rise_k = adiabatic_rise(j_a_mm2, dur_ms * 1e-3, 25.0)
    assert ref_rise_k is not None

    pulse = solve_multilayer_via_pulse_3d(
        sec,
        current_a=current_a,
        duration_ms=dur_ms,
        ambient_temp_c=25.0,
        refinement=2,
        n_steps=20,
        time_scheme="crank_nicolson",
        adiabatic_bc=True,
        shell_only=True,
    )
    assert pulse["energy_rel"] < 1e-4
    assert math.isclose(pulse["peak_delta_t_k"], ref_rise_k, rel_tol=0.02), (
        f"Got {pulse['peak_delta_t_k']:.3f} K vs analytical adiabatic {ref_rise_k:.3f} K"
    )
    assert pulse["hot_resistance_ohm"] > pulse["cold_resistance_ohm"]


def test_via_pulse_3d_spreading_cools_below_adiabatic_and_recommends_parallel():
    sec = _make_2layer_via()
    res_ad = solve_multilayer_via_pulse_3d(
        sec, current_a=8.0, duration_ms=10.0, ambient_temp_c=25.0,
        refinement=1, n_steps=16, adiabatic_bc=True, rise_limit_k=15.0,
    )
    res_sp = solve_multilayer_via_pulse_3d(
        sec, current_a=8.0, duration_ms=10.0, ambient_temp_c=25.0,
        refinement=1, n_steps=16, adiabatic_bc=False, h_conv_w_per_m2k=20.0,
        thermal_outer_radius_mm=6.0, rise_limit_k=15.0,
    )
    assert res_sp["peak_delta_t_k"] < res_ad["peak_delta_t_k"]
    assert res_sp["energy_rel"] < 1e-4
    assert res_ad["provenance"]["conservation"]["passed"] is True
    assert res_sp["peak_temp_series_c"][-1] > res_sp["peak_temp_series_c"][0]
    if res_sp["exceeds_limit"]:
        assert res_sp["recommended_parallel_vias"] >= 2
    else:
        assert res_sp["recommended_parallel_vias"] == pytest.approx(1)


def test_via_3d_thermomechanical_reliability_coupling():
    from eprjphys.solvers.via_fem_3d import evaluate_via_3d_thermomechanical_reliability

    sec = _make_2layer_via()
    res_lo = evaluate_via_3d_thermomechanical_reliability(
        sec,
        current_a=1.5,
        refinement=1,
        thermal_model="network",
        ambient_temp_c=25.0,
        h_conv_w_per_m2k=15.0,
        thermal_outer_radius_mm=8.0,
        target_cycles=1000,
    )
    res_hi = evaluate_via_3d_thermomechanical_reliability(
        sec,
        current_a=4.0,
        refinement=1,
        thermal_model="network",
        ambient_temp_c=25.0,
        h_conv_w_per_m2k=15.0,
        thermal_outer_radius_mm=8.0,
        target_cycles=1000,
    )
    assert res_lo["confidence_level"] == "screen_only"
    assert res_lo["electrothermal_confidence"] == "verified"
    assert res_lo["provenance"]["conservation"]["passed"] is True
    assert res_hi["provenance"]["conservation"]["passed"] is True
    assert res_hi["hot_resistance_ohm"] > res_lo["hot_resistance_ohm"]
    assert res_hi["peak_via_temp_c"] > res_lo["peak_via_temp_c"]
    assert res_hi["barrel_thickness_mm"] == pytest.approx(
        sum(layer.thickness_mm for layer in sec.layers) + sum(sec.dielectric_gaps_mm)
    )
    assert res_hi["cte_fatigue"]["confidence_level"] == "screen_only"
    assert res_hi["n50_cycles"] is not None and res_lo["n50_cycles"] is not None
    assert res_hi["n50_cycles"] < res_lo["n50_cycles"]
