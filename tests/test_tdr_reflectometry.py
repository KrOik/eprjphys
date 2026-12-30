"""Tests for TDR impedance profile synthesizer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.tdr_reflectometry import ChannelSegment, synthesize_tdr_profile


def test_matched_50ohm_line_is_flat_and_verified() -> None:
    res = synthesize_tdr_profile(
        [ChannelSegment(kind="tline", label="Main", z0_ohm=50.0, delay_ps=300.0)],
        z_ref_ohm=50.0,
        load_ohm=50.0,
        rise_time_ps=35.0,
    )
    assert res["passive"] is True
    assert res["confidence_level"] == "verified"
    assert res["max_s11_mag"] < 1e-12
    assert abs(res["z_max_ohm"] - 50.0) < 0.2
    assert abs(res["z_min_ohm"] - 50.0) < 0.2
    assert res["discontinuities"] == []


def test_impedance_plateau_and_lumped_discontinuities() -> None:
    plateau = synthesize_tdr_profile(
        [
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=150.0),
            ChannelSegment(kind="tline", z0_ohm=75.0, delay_ps=250.0),
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=150.0),
        ],
        z_ref_ohm=50.0,
        load_ohm=50.0,
        rise_time_ps=30.0,
    )
    assert 72.0 <= plateau["z_max_ohm"] <= 78.0
    assert any(d["kind"] == "impedance_plateau" for d in plateau["discontinuities"])

    ind_peak = synthesize_tdr_profile(
        [
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=150.0),
            ChannelSegment(kind="series_l", value_nh=2.0),
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=200.0),
        ],
        z_ref_ohm=50.0,
        load_ohm=50.0,
        rise_time_ps=35.0,
    )
    assert ind_peak["z_max_ohm"] > 58.0
    assert ind_peak["passive"] is True

    cap_dip = synthesize_tdr_profile(
        [
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=150.0),
            ChannelSegment(kind="shunt_c", value_pf=0.8),
            ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=200.0),
        ],
        z_ref_ohm=50.0,
        load_ohm=50.0,
        rise_time_ps=35.0,
    )
    assert cap_dip["z_min_ohm"] < 42.0
    assert cap_dip["passive"] is True


def test_lossy_line_downgrades_confidence_and_validates_inputs() -> None:
    lossy = synthesize_tdr_profile(
        [ChannelSegment(kind="tline", z0_ohm=50.0, delay_ps=200.0, loss_db_per_ghz=0.5)],
        load_ohm=math.inf,
    )
    assert lossy["confidence_level"] == "screen_only"
    assert lossy["passive"] is True
    assert lossy["load_ohm"] is None

    with pytest.raises(ValueError):
        synthesize_tdr_profile([])
