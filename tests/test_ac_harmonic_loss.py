"""Tests for multi-harmonic nonsinusoidal AC copper loss (1D analytical & 2D MQS FEM)."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.ac_harmonic_loss import (
    compute_waveform_harmonics,
    evaluate_harmonic_ac_copper_loss,
)
from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section


def test_parseval_energy_capture_across_waveforms() -> None:
    tri = compute_waveform_harmonics(
        "triangular", i_dc_a=5.0, i_peak_a=1.5, duty_cycle=0.35, n_harmonics=25
    )
    assert tri["energy_capture_pct"] > 99.9

    trap = compute_waveform_harmonics(
        "trapezoidal", i_dc_a=0.0, i_peak_a=4.0, duty_cycle=0.4, rise_frac=0.03, n_harmonics=40
    )
    assert trap["energy_capture_pct"] > 99.5

    sq = compute_waveform_harmonics(
        "square", i_dc_a=0.0, i_peak_a=2.0, duty_cycle=0.5, n_harmonics=80
    )
    assert sq["energy_capture_pct"] > 99.5

    # Duty-cycle symmetry: D and (1-D) have identical triangular harmonic magnitudes.
    t1 = compute_waveform_harmonics("triangular", i_peak_a=2.0, duty_cycle=0.3, n_harmonics=10)
    t2 = compute_waveform_harmonics("triangular", i_peak_a=2.0, duty_cycle=0.7, n_harmonics=10)
    for h1, h2 in zip(t1["harmonics"], t2["harmonics"], strict=True):
        assert math.isclose(h1["i_rms_a"], h2["i_rms_a"], abs_tol=1e-12)


def test_pure_dc_limit_and_triangular_high_freq_loss_increase() -> None:
    dc_only = evaluate_harmonic_ac_copper_loss(
        "triangular", i_dc_a=5.0, i_peak_a=0.0, f_sw_hz=500.0e3, foil_mode="analytical_1d"
    )
    assert math.isclose(dc_only["f_eff"], 1.0, abs_tol=1e-12)
    assert dc_only["p_ac_loss_w_m"] == 0.0

    low_f = evaluate_harmonic_ac_copper_loss(
        "triangular", i_dc_a=1.0, i_peak_a=2.0, f_sw_hz=10.0e3, thickness_um=140.0
    )
    high_f = evaluate_harmonic_ac_copper_loss(
        "triangular", i_dc_a=1.0, i_peak_a=2.0, f_sw_hz=1.0e6, thickness_um=140.0
    )
    assert high_f["f_eff"] > low_f["f_eff"] > 1.0
    assert high_f["p_total_w_m"] > high_f["p_dc_ref_exact_w_m"] * 0.999


def test_pure_sine_fem2d_matches_single_frequency_foil_ac_2d() -> None:
    w_mm, t_um, gap_um, f_hz = 2.0, 70.0, 200.0, 2.0e6
    res = evaluate_harmonic_ac_copper_loss(
        "sine",
        width_mm=w_mm,
        thickness_um=t_um,
        gap_um=gap_um,
        i_dc_a=0.0,
        i_peak_a=math.sqrt(2.0),  # exactly 1.0 A RMS
        f_sw_hz=f_hz,
        n_harmonics=1,
        temp_c=25.0,
        foil_mode="fem_2d",
        cells_per_skin=3.0,
    )
    assert res["model_basis"] == "numerical"
    assert res["f_eff"] > 1.0
    assert math.isclose(res["i_rms_exact_a"], 1.0, abs_tol=1e-12)
    # Cross-check exact match against direct solve_2d_eddy_cross_section call.
    t_mm, g_mm = t_um * 1e-3, gap_um * 1e-3
    rho = 1.7241e-8 * (1.0 + 0.00393 * 5.0)
    zc = 0.5 * g_mm + 0.5 * t_mm
    direct = solve_2d_eddy_cross_section(
        [
            Conductor2D(
                "hot",
                -0.5 * w_mm,
                0.5 * w_mm,
                zc - 0.5 * t_mm,
                zc + 0.5 * t_mm,
                "signal",
                1.0,
                rho_ohm_m=rho,
            ),
            Conductor2D(
                "ret",
                -0.5 * w_mm,
                0.5 * w_mm,
                -zc - 0.5 * t_mm,
                -zc + 0.5 * t_mm,
                "return",
                -1.0,
                rho_ohm_m=rho,
            ),
        ],
        frequency_hz=f_hz,
        currents_rms_a=[1.0, -1.0],
        temp_c=25.0,
        roughness_model="smooth",
        cells_per_skin=3.0,
        include_z_matrix=False,
        include_proximity_breakdown=False,
    )
    assert math.isclose(
        res["p_total_w_m"], direct["conductors"][0]["loss_w_m"], rel_tol=1e-10
    )


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="duty_cycle"):
        compute_waveform_harmonics("triangular", duty_cycle=1.2)
    with pytest.raises(ValueError, match="custom_harmonics"):
        compute_waveform_harmonics("custom")
