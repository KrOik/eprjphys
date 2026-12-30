"""Tests for causal high-speed SerDes channel eye & statistical BER estimator."""

from __future__ import annotations

import pytest

from eprjphys.solvers.channel_eye_ber import ChannelEyeSpec, analyze_channel_eye_ber


def test_zero_loss_ideal_channel_recovers_full_eye() -> None:
    res = analyze_channel_eye_ber(
        ChannelEyeSpec(
            data_rate_gbps=10.0,
            length_mm=0.0,
            loss_db_per_cm_at_5ghz=0.0,
            tx_amplitude_v=0.8,
            tx_rise_time_ps=12.0,
            noise_rms_mv=0.0,
            rj_rms_ps=0.0,
        )
    )
    assert res["confidence_level"] == "screen_only"
    assert abs(res["v_eye_pda_v"] - 0.8) / 0.8 < 0.02
    assert res["v_eye_pda_v"] <= res["v_eye_ber_v"] + 1e-12
    assert res["eye_width_ui"] > 0.7


def test_equalization_opens_high_loss_eye_and_length_degrades() -> None:
    short_ch = analyze_channel_eye_ber(
        ChannelEyeSpec(data_rate_gbps=16.0, length_mm=80.0, loss_db_per_cm_at_5ghz=0.45)
    )
    long_raw = analyze_channel_eye_ber(
        ChannelEyeSpec(data_rate_gbps=25.0, length_mm=300.0, loss_db_per_cm_at_5ghz=0.45)
    )
    long_eq = analyze_channel_eye_ber(
        ChannelEyeSpec(
            data_rate_gbps=25.0,
            length_mm=300.0,
            loss_db_per_cm_at_5ghz=0.45,
            tx_ffe_taps=(-0.05, 0.80, -0.15),
            ctle_dc_gain_db=-6.0,
            dfe_taps=3,
        )
    )
    assert long_raw["v_eye_ber_v"] < short_ch["v_eye_ber_v"]
    assert long_raw["v_eye_pda_v"] <= long_raw["v_eye_ber_v"] <= 2.0 * long_raw["main_cursor_v"]
    # High-loss 23+ dB channel starts closed; FFE + CTLE + DFE reopens it.
    assert long_raw["v_eye_pda_v"] == 0.0
    assert long_eq["v_eye_pda_v"] > long_raw["v_eye_pda_v"]
    assert long_eq["v_eye_ber_v"] > long_raw["v_eye_ber_v"]

    with pytest.raises(ValueError):
        analyze_channel_eye_ber(ChannelEyeSpec(ctle_dc_gain_db=3.0))
