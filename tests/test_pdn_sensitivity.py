"""Independent verification for PDN adjoint sensitivities and Woodbury decap optimizer."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.solvers.pdn_sensitivity import (
    PdnDecapPort,
    compare_pdn_thermal_corners,
    compute_pdn_port_sensitivities,
    optimize_pdn_decaps,
)


def _make_2stage_pdn_copper_z(f_hz: np.ndarray) -> np.ndarray:
    """Build a reciprocal passive 3-port copper impedance matrix (Port 0=IC, 1=Bulk, 2=HF)."""
    s = 2j * np.pi * f_hz
    # Common plane resistance + inductance, plus branch impedance to each cap pad.
    z_plane = 0.004 + s * 0.25e-9
    z_1 = 0.006 + s * 1.4e-9
    z_2 = 0.008 + s * 0.5e-9
    f_n = f_hz.size
    z = np.zeros((f_n, 3, 3), dtype=complex)
    z[:, 0, 0] = z_plane + 0.003 + s * 0.3e-9
    z[:, 1, 1] = z_plane + z_1
    z[:, 2, 2] = z_plane + z_2
    z[:, 0, 1] = z[:, 1, 0] = z_plane
    z[:, 0, 2] = z[:, 2, 0] = z_plane
    z[:, 1, 2] = z[:, 2, 1] = z_plane
    return z


def test_adjoint_sensitivities_match_central_finite_differences():
    f_hz = np.geomspace(1e4, 2e8, 25)
    z_cu = _make_2stage_pdn_copper_z(f_hz)
    ports = (
        PdnDecapPort(1, "C1", c_f=10e-6, esr_ohm=0.008, esl_h=1.0e-9),
        PdnDecapPort(2, "C2", c_f=100e-9, esr_ohm=0.025, esl_h=0.5e-9),
    )
    sens = compute_pdn_port_sensitivities(f_hz, z_cu, ports, z_target_ohm=0.05)

    def _zmag_for(p_list: tuple[PdnDecapPort, ...]) -> np.ndarray:
        return np.asarray(
            compute_pdn_port_sensitivities(f_hz, z_cu, p_list, z_target_ohm=0.05)["z_mag_ohm"]
        )

    for p_idx, p in enumerate(ports):
        # Test C derivative (h=1e-4 balances truncation vs cancellation at 200 MHz)
        h_c = 1e-4 * p.c_f
        p_plus = list(ports)
        p_minus = list(ports)
        p_plus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f + h_c, p.esr_ohm, p.esl_h)
        p_minus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f - h_c, p.esr_ohm, p.esl_h)
        fd_c = (_zmag_for(tuple(p_plus)) - _zmag_for(tuple(p_minus))) / (2.0 * h_c)
        ana_c = np.asarray(sens["ports"][p_idx]["d_zmag_d_c_ohm_per_f"])
        scale_c = np.maximum(np.abs(fd_c), 1e-6 / p.c_f)
        assert np.max(np.abs(ana_c - fd_c) / scale_c) < 1e-5

        # Test ESR derivative
        h_r = 1e-4 * p.esr_ohm
        p_plus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f, p.esr_ohm + h_r, p.esl_h)
        p_minus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f, p.esr_ohm - h_r, p.esl_h)
        fd_r = (_zmag_for(tuple(p_plus)) - _zmag_for(tuple(p_minus))) / (2.0 * h_r)
        ana_r = np.asarray(sens["ports"][p_idx]["d_zmag_d_esr_ohm_per_ohm"])
        scale_r = np.maximum(np.abs(fd_r), 1e-6 / p.esr_ohm)
        assert np.max(np.abs(ana_r - fd_r) / scale_r) < 1e-5

        # Test ESL derivative
        h_l = 1e-4 * p.esl_h
        p_plus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f, p.esr_ohm, p.esl_h + h_l)
        p_minus[p_idx] = PdnDecapPort(p.port_index, p.name, p.c_f, p.esr_ohm, p.esl_h - h_l)
        fd_l = (_zmag_for(tuple(p_plus)) - _zmag_for(tuple(p_minus))) / (2.0 * h_l)
        ana_l = np.asarray(sens["ports"][p_idx]["d_zmag_d_esl_ohm_per_h"])
        scale_l = np.maximum(np.abs(fd_l), 1e-6 / p.esl_h)
        assert np.max(np.abs(ana_l - fd_l) / scale_l) < 1e-5


def test_woodbury_optimizer_suppresses_antiresonance_and_droop():
    # Evaluate over 100 kHz - 30 MHz where decoupling caps dominate anti-resonance.
    f_hz = np.geomspace(1e5, 3e7, 120)
    z_cu = _make_2stage_pdn_copper_z(f_hz)
    # Sharp underdamped anti-resonance between 22 uF (low ESR) and 100 nF (low ESR).
    ports = (
        PdnDecapPort(1, "C_bulk", c_f=22e-6, esr_ohm=0.002, esl_h=1.0e-9),
        PdnDecapPort(2, "C_hf", c_f=100e-9, esr_ohm=0.003, esl_h=0.5e-9),
    )
    opt = optimize_pdn_decaps(
        f_hz,
        z_cu,
        ports,
        z_target_ohm=0.14,
        max_edits=2,
        load_step={
            "step_a": 2.0,
            "slew_a_per_us": 20.0,
            "bandwidth_hz": 5e5,
        },
    )
    assert opt["woodbury_vs_full_rel_err"] < 1e-10
    assert opt["provenance"]["conservation"]["passed"] is True
    assert len(opt["edits"]) >= 1
    assert opt["optimized_worst_ratio"] < opt["baseline_worst_ratio"]
    assert opt["target_met"] is True
    assert opt["transient_before"]["full"]["undershoot_mv"] > 0.0
    assert opt["transient_after"]["full"]["undershoot_mv"] > 0.0
    assert math.isfinite(opt["transient_after"]["full"]["undershoot_mv"])


def test_pdn_thermal_corners_mlcc_derating():
    f_hz = np.geomspace(1e4, 5e7, 60)
    z_cu = _make_2stage_pdn_copper_z(f_hz)
    ports_y5v = (
        PdnDecapPort(1, "C_bulk", c_f=10e-6, esr_ohm=0.01, esl_h=0.8e-9, dielectric="Y5V"),
        PdnDecapPort(2, "C_hf", c_f=100e-9, esr_ohm=0.02, esl_h=0.5e-9, dielectric="C0G"),
    )
    res = compare_pdn_thermal_corners(
        f_hz, z_cu, ports_y5v, temps_c=(25.0, 85.0), bias_voltage_v=0.0, z_target_ohm=0.1
    )
    c25, c85 = res["corners"]
    assert c85["copper_rho_scale"] > 1.2
    # Y5V loses capacitance steeply at 85 C, whereas C0G stays flat.
    y5v_85 = next(p for p in c85["derated_ports"] if p["name"] == "C_bulk")
    c0g_85 = next(p for p in c85["derated_ports"] if p["name"] == "C_hf")
    assert y5v_85["ratio"] < 0.5
    assert math.isclose(c0g_85["ratio"], 1.0, rel_tol=1e-6)


def test_board_pdn_sensitivity_study_synthetic():
    from eprjphys.core.ir import (
        BoardGeometry,
        BoardOutline,
        Component,
        Pad,
        StackupLayer,
    )
    from eprjphys.solvers.pdn_sensitivity import board_pdn_sensitivity_study

    stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6, material="copper"),
        StackupLayer(
            name="Diel1", index=1, kind="dielectric", thickness_m=0.15e-3, material="fr4"
        ),
        StackupLayer(name="Inner1", index=2, kind="copper", thickness_m=35e-6, material="copper"),
    ]
    board = BoardGeometry(
        name="pdn_demo",
        stackup=stackup,
        outline=BoardOutline(exterior_mm=[(0, 0), (30, 0), (30, 30), (0, 30)]),
        components=[
            Component(refdes="U1", component_id="U1", layer="TopLayer", x_mm=15.0, y_mm=15.0),
            Component(
                refdes="C1", component_id="C1", layer="TopLayer", x_mm=12.0, y_mm=15.0,
                value="22uF", footprint="0805", attributes={"Dielectric": "X5R"},
            ),
            Component(
                refdes="C2", component_id="C2", layer="TopLayer", x_mm=17.0, y_mm=15.0,
                value="100nF", footprint="0402", attributes={"Dielectric": "X7R"},
            ),
        ],
        pads=[
            Pad(
                refdes="U1", pin="1", net="VDD", layer="TopLayer",
                x_mm=15.0, y_mm=15.0, width_mm=0.5, height_mm=0.5,
            ),
            Pad(
                refdes="C1", pin="1", net="VDD", layer="TopLayer",
                x_mm=11.5, y_mm=15.0, width_mm=0.8, height_mm=0.8,
            ),
            Pad(
                refdes="C1", pin="2", net="GND", layer="TopLayer",
                x_mm=12.5, y_mm=15.0, width_mm=0.8, height_mm=0.8,
            ),
            Pad(
                refdes="C2", pin="1", net="VDD", layer="TopLayer",
                x_mm=16.6, y_mm=15.0, width_mm=0.5, height_mm=0.5,
            ),
            Pad(
                refdes="C2", pin="2", net="GND", layer="TopLayer",
                x_mm=17.4, y_mm=15.0, width_mm=0.5, height_mm=0.5,
            ),
        ],
    )
    res = board_pdn_sensitivity_study(board, "VDD", "U1", ground_net="GND", z_target_ohm=0.15)
    assert res["n_decaps"] == 2
    assert res["optimization"]["woodbury_vs_full_rel_err"] < 1e-10
    assert len(res["thermal_corners"]["corners"]) == 2
