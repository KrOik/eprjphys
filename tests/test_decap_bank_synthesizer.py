"""Tests for decoupling capacitor bank PDN impedance analyzer & synthesizer."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.decap_bank_synthesizer import (
    DecapCandidate,
    evaluate_pdn_decap_bank,
    synthesize_decap_bank,
)


def test_single_rlc_cap_srf_equals_exact_esr_and_passive() -> None:
    cap = DecapCandidate(
        "single_100nf", capacitance_uf=0.1, esr_ohm=0.04, esl_nh=0.5, mount_l_nh=0.5
    )
    c_f = 0.1e-6
    l_h = 1.0e-9
    f_srf = 1.0 / (2.0 * math.pi * math.sqrt(l_h * c_f))
    res = evaluate_pdn_decap_bank(
        {"single_100nf": 1},
        library=(cap,),
        r_vrm_ohm=math.inf,
        l_vrm_nh=math.inf,
        c_plane_pf=0.0,
        f_min_hz=f_srf * 0.5,
        f_max_hz=f_srf * 2.0,
        n_points=2001,
    )
    assert res["passive"] is True
    assert res["confidence_level"] == "verified"
    assert math.isclose(min(res["z_mag_ohm"]), 0.04, rel_tol=1e-4)


def test_antiresonance_peak_detected_between_separated_decades() -> None:
    lib = (
        DecapCandidate("bulk_10uf", 10.0, 0.005, 1.0, 0.5),
        DecapCandidate("hf_100nf", 0.1, 0.010, 0.4, 0.4),
    )
    res = evaluate_pdn_decap_bank(
        {"bulk_10uf": 1, "hf_100nf": 1},
        library=lib,
        r_vrm_ohm=math.inf,
        l_vrm_nh=math.inf,
        c_plane_pf=0.0,
        f_min_hz=1e5,
        f_max_hz=1e8,
        n_points=400,
    )
    assert len(res["antiresonance_peaks"]) >= 1
    assert res["antiresonance_peaks"][0]["z_ohm"] > 0.05


def test_synthesize_decap_bank_meets_target_and_validates() -> None:
    syn = synthesize_decap_bank(
        z_target_ohm=0.05,
        r_vrm_ohm=0.005,
        l_vrm_nh=80.0,
        c_plane_pf=500.0,
        f_min_hz=1e4,
        f_max_hz=2e8,
        max_total_caps=40,
    )
    assert syn["passive"] is True
    assert syn["compliant"] is True, (syn["max_z_ohm"], syn["counts"])
    assert syn["max_z_ohm"] <= 0.05
    assert syn["max_z_ohm"] < syn["before_max_z_ohm"]
    assert syn["violation_bins"] == 0
    assert syn["total_caps"] <= 40

    with pytest.raises(ValueError):
        synthesize_decap_bank(max_total_caps=0)
