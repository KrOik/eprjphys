"""Tests for PCB flexural modal vibration, Steinberg fatigue & acoustic resonance."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.pcb_modal_vibration import PcbVibrationSpec, analyze_pcb_modal_vibration


def test_isotropic_ssss_matches_exact_navier_and_scaling() -> None:
    a_mm, b_mm, h_mm = 100.0, 80.0, 1.6
    e_gpa, nu, rho = 22.0, 0.14, 1900.0
    psd = 0.04
    q_val = 15.0
    res = analyze_pcb_modal_vibration(
        PcbVibrationSpec(
            length_x_mm=a_mm,
            width_y_mm=b_mm,
            thickness_mm=h_mm,
            e_x_gpa=e_gpa,
            nu_xy=nu,
            density_kg_m3=rho,
            boundary="ssss",
            psd_g2_hz=psd,
            damping_q=q_val,
        )
    )
    assert res["modal_confidence"] == "verified"
    d_rig = (e_gpa * 1e9) * ((h_mm * 1e-3) ** 3) / (12.0 * (1.0 - nu * nu))
    f_ref = (
        0.5
        * math.pi
        * math.sqrt(d_rig / (rho * h_mm * 1e-3))
        * (1.0 / (a_mm * 1e-3) ** 2 + 1.0 / (b_mm * 1e-3) ** 2)
    )
    assert math.isclose(res["f_1_hz"], f_ref, rel_tol=1e-12)
    g_rms_ref = math.sqrt(0.5 * math.pi * f_ref * q_val * psd)
    assert math.isclose(res["g_rms"], g_rms_ref, rel_tol=1e-12)

    # Exact scaling: 2x thickness -> 2x f_1; 2x lateral dims -> 0.25x f_1
    r_2h = analyze_pcb_modal_vibration(PcbVibrationSpec(thickness_mm=2.0 * h_mm))
    r_2l = analyze_pcb_modal_vibration(
        PcbVibrationSpec(length_x_mm=2.0 * a_mm, width_y_mm=2.0 * b_mm)
    )
    assert math.isclose(r_2h["f_1_hz"], 2.0 * res["f_1_hz"], rel_tol=1e-12)
    assert math.isclose(r_2l["f_1_hz"], 0.25 * res["f_1_hz"], rel_tol=1e-12)


def test_boundary_stiffness_ordering_and_acoustic_resonance() -> None:
    f_cccc = analyze_pcb_modal_vibration(PcbVibrationSpec(boundary="cccc"))["f_1_hz"]
    f_scsc = analyze_pcb_modal_vibration(PcbVibrationSpec(boundary="scsc"))["f_1_hz"]
    f_ssss = analyze_pcb_modal_vibration(PcbVibrationSpec(boundary="ssss"))["f_1_hz"]
    f_cfff = analyze_pcb_modal_vibration(PcbVibrationSpec(boundary="cfff"))["f_1_hz"]
    assert f_cccc > f_scsc > f_ssss > f_cfff

    hit = analyze_pcb_modal_vibration(
        PcbVibrationSpec(boundary="ssss", switching_freqs_khz=(f_ssss / 1000.0,))
    )
    assert hit["acoustic_resonance_risk"] is True
    assert len(hit["acoustic_hits"]) >= 1

    with pytest.raises(ValueError):
        analyze_pcb_modal_vibration(PcbVibrationSpec(nu_xy=0.6))
