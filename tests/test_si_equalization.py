"""Analytical and line-model verification tests for SerDes FFE/CTLE/DFE equalization."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.si_equalization import (
    CtleSpec,
    DfeSpec,
    FfeSpec,
    compute_pulse_response,
    evaluate_equalized_channel,
    evaluate_thermal_equalization_corners,
    optimize_channel_equalization,
)
from eprjphys.solvers.si_line_rlgc import LineSpec, line_abcd, scattering


def test_ideal_unit_channel_zero_isi() -> None:
    f_hz = np.linspace(0.0, 40.0e9, 256)
    h_unit = np.ones_like(f_hz, dtype=complex)
    ev = evaluate_equalized_channel(f_hz, h_unit, bit_rate_hz=10.0e9, v_swing_v=1.2)
    assert ev["model_basis"] == "numerical"
    assert ev["confidence_level"] == "verified"
    assert math.isclose(ev["raw"]["main_cursor_v"], 1.2, rel_tol=1.0e-6, abs_tol=1.0e-6)
    assert ev["raw"]["residual_isi_v"] < 1.0e-6
    assert math.isclose(ev["raw"]["eye_open_v"], 1.2, rel_tol=1.0e-6, abs_tol=1.0e-6)


def test_exact_ctle_cancels_first_order_rc_channel() -> None:
    """Exact CTLE zero at f_c cancels a 1st-order RC pole and opens the NRZ eye."""
    f_c = 1.5e9
    f_hz = np.linspace(0.0, 60.0e9, 512)
    h_rc = 1.0 / (1.0 + 1j * (f_hz / f_c))
    # Exact zero at f_c with high-frequency poles far above Nyquist.
    ctle = CtleSpec(dc_gain_db=0.0, f_zero_hz=f_c, f_pole1_hz=40.0e9, f_pole2_hz=40.0e9)
    ev = evaluate_equalized_channel(f_hz, h_rc, bit_rate_hz=10.0e9, v_swing_v=1.0, ctle=ctle)
    assert ev["equalized"]["eye_open_v"] > ev["raw"]["eye_open_v"]
    assert ev["equalized"]["residual_isi_v"] < ev["raw"]["residual_isi_v"]


def test_dfe_exact_cancellation_and_clamp_saturation() -> None:
    """1-tap DFE cancels h[1] exactly when unclamped and clips accurately when saturated."""
    # Exact FFT frequency bins for n_ui=64, samples_per_ui=16 -> zero interpolation error.
    br = 10.0e9
    f_hz = np.fft.rfftfreq(64 * 16, d=(1.0 / br) / 16)
    # Construct causal FIR channel with known post-cursor ISI: H(f) = 1 + 0.3*exp(-j*2*pi*f*Tb).
    t_ui = 1.0 / br
    h_fir = 1.0 + 0.30 * np.exp(-1j * 2.0 * math.pi * f_hz * t_ui)

    pulse = compute_pulse_response(f_hz, h_fir, bit_rate_hz=br, v_swing_v=1.0)
    idx_main = pulse["main_cursor_idx"]
    assert math.isclose(pulse["cursors_v"][idx_main], 1.0, abs_tol=1.0e-6)
    assert math.isclose(pulse["cursors_v"][idx_main + 1], 0.30, abs_tol=1.0e-6)

    ev_free = evaluate_equalized_channel(
        f_hz, h_fir, bit_rate_hz=br, v_swing_v=1.0, dfe=DfeSpec(n_taps=1, tap_limits_v=(0.50,))
    )
    assert ev_free["equalized"]["dfe_saturated"] == [False]
    assert math.isclose(ev_free["equalized"]["dfe_taps_v"][0], 0.30, abs_tol=1.0e-6)
    assert ev_free["equalized"]["residual_isi_v"] < 1.0e-6

    ev_clip = evaluate_equalized_channel(
        f_hz, h_fir, bit_rate_hz=br, v_swing_v=1.0, dfe=DfeSpec(n_taps=1, tap_limits_v=(0.15,))
    )
    assert ev_clip["equalized"]["dfe_saturated"] == [True]
    assert math.isclose(ev_clip["equalized"]["dfe_taps_v"][0], 0.15, abs_tol=1.0e-12)
    assert math.isclose(ev_clip["equalized"]["residual_isi_v"], 0.15, abs_tol=1.0e-6)


def test_optimize_eq_improves_lossy_20gbps_microstrip() -> None:
    line = LineSpec(
        length_mm=180.0, z0_ohm=50.0, eps_eff=3.3, er=4.2, tan_delta=0.020, roughness="hvlp"
    )
    br = 20.0e9
    f_hz = np.linspace(0.0, 45.0e9, 300)
    s21 = scattering(line_abcd(f_hz, line), ref=50.0)[:, 1, 0]
    opt = optimize_channel_equalization(
        f_hz, s21, bit_rate_hz=br, v_swing_v=1.0, dfe=DfeSpec(n_taps=1, tap_limits_v=(0.12,))
    )
    assert opt["best_pda_margin_v"] > opt["baseline_pda_margin_v"]
    assert opt["best_eye_open_v"] > opt["baseline_eye_open_v"]


def test_thermal_equalization_corners_monotonic_erosion() -> None:
    line = LineSpec(
        length_mm=140.0, z0_ohm=50.0, eps_eff=3.3, er=4.2, tan_delta=0.018, roughness="hvlp"
    )
    res = evaluate_thermal_equalization_corners(
        line,
        bit_rate_hz=16.0e9,
        temps_c=(25.0, 85.0, 105.0),
        dfe=DfeSpec(n_taps=1, tap_limits_v=(0.12,)),
    )
    margins = [c["fixed_eq_pda_margin_v"] for c in res["corners"]]
    assert margins[0] > margins[1] > margins[2]
    assert res["fixed_eq_margin_erosion_v"] > 0.0


def test_equalization_validation_guards() -> None:
    with pytest.raises(ValueError):
        FfeSpec(c_pre=-0.4, c_main=0.5, c_post=-0.4)
    with pytest.raises(ValueError):
        CtleSpec(dc_gain_db=0.0, f_zero_hz=0.0)
    with pytest.raises(ValueError):
        DfeSpec(n_taps=1, tap_limits_v=(-0.1,))
