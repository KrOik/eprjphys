"""Independent benchmarks for nonlinear IBIS PRBS eye-diagram simulation."""

from __future__ import annotations

import numpy as np

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_transient import (
    SwitchingWeights,
    generate_prbs_bits,
    solve_board_ibis_prbs_eye,
    solve_ibis_prbs_eye,
)
from eprjphys.solvers.si_line_rlgc import LineSpec

_MATCHED_CMOS_50 = """
[IBIS Ver] 7.2
[Component] DRV_M
[Model] CMOS_Z
Model_type Output
C_comp  0.0pF  0.0pF  0.0pF
[Voltage Range] 3.0V 2.7V 3.3V
[Pullup]
-1.0  0.0204124145  0.02  0.02
 0.0  0.0           0.0   0.0
 3.0 -0.0612372436 -0.06 -0.06
 4.0 -0.0816496581 -0.08 -0.08
[Pulldown]
-1.0 -0.0204124145 -0.02 -0.02
 0.0  0.0           0.0   0.0
 3.0  0.0612372436  0.06  0.06
 4.0  0.0816496581  0.08  0.08
[Ramp]
dV/dt_r 1.8/0.08n  1.5/0.1n  2.0/0.06n
dV/dt_f 1.8/0.08n  1.5/0.1n  2.0/0.06n
R_load  50ohm
"""


def _linear_weights(edge: str, edge_s: float) -> SwitchingWeights:
    if edge == "rising":
        return SwitchingWeights(
            times_s=np.array([0.0, edge_s]),
            k_pullup=np.array([0.0, 1.0]),
            k_pulldown=np.array([1.0, 0.0]),
            edge="rising",
            corner="typ",
            extraction_mode="dual_waveform",
            fixture_reproduction_max_err_v=0.0,
        )
    return SwitchingWeights(
        times_s=np.array([0.0, edge_s]),
        k_pullup=np.array([1.0, 0.0]),
        k_pulldown=np.array([0.0, 1.0]),
        edge="falling",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )


def test_prbs_generator_balanced_and_deterministic():
    b1 = generate_prbs_bits(7, 127, seed=0x7F)
    b2 = generate_prbs_bits(7, 127, seed=0x7F)
    assert b1 == b2
    assert len(b1) == 127
    assert b1.count("1") == 64 and b1.count("0") == 63


def test_ibis_prbs_eye_matched_lossless_open():
    doc = parse_ibis(_MATCHED_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    wr = _linear_weights("rising", 50e-12)
    wf = _linear_weights("falling", 50e-12)
    res = solve_ibis_prbs_eye(
        driver,
        bit_rate_gbps=1.0,
        prbs_order=7,
        n_bits=40,
        warmup_bits=5,
        z0_ohm=50.0,
        delay_s=0.4e-9,
        load_ohm=50.0,
        line_model="bergeron",
        samples_per_ui=32,
        w_rise=wr,
        w_fall=wf,
    )
    assert res["eye_open"] is True
    assert res["eye_height_v"] > 0.85 * res["dc_swing_v"]
    assert res["eye_width_ui"] > 0.85
    assert res["max_kcl_residual_a"] < 1e-9
    assert res["provenance"]["conservation"]["passed"] is True
    assert len(res["eye_traces_v"]) > 0
    assert len(res["eye_traces_v"][0]) == 33


def test_ibis_prbs_eye_causal_skin_loss_degrades_opening():
    doc = parse_ibis(_MATCHED_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    wr = _linear_weights("rising", 60e-12)
    wf = _linear_weights("falling", 60e-12)
    spec = LineSpec(
        length_mm=300.0,
        z0_ohm=50.0,
        eps_eff=3.2,
        width_mm=0.10,
        t_mm=0.018,
        roughness="standard_ed",
    )
    berg = solve_ibis_prbs_eye(
        driver,
        bit_rate_gbps=2.0,
        n_bits=40,
        warmup_bits=6,
        z0_ohm=50.0,
        delay_s=spec.delay_s,
        load_ohm=50.0,
        line_model="bergeron",
        samples_per_ui=24,
        w_rise=wr,
        w_fall=wf,
    )
    causal = solve_ibis_prbs_eye(
        driver,
        bit_rate_gbps=2.0,
        n_bits=40,
        warmup_bits=6,
        z0_ohm=50.0,
        delay_s=spec.delay_s,
        load_ohm=50.0,
        line_model="lossy_causal",
        line_spec=spec,
        rlgc_sections=28,
        samples_per_ui=24,
        w_rise=wr,
        w_fall=wf,
    )
    assert causal["foster_skin"] is not None
    assert causal["eye_height_v"] < berg["eye_height_v"]
    assert causal["max_kcl_residual_a"] < 1e-8


def test_ibis_prbs_eye_asymmetric_driver_shows_dcd():
    doc = parse_ibis(_MATCHED_CMOS_50)
    driver = doc.resolve_model("CMOS_Z")[0]
    # Strongly asymmetric rise vs fall edge produces measurable duty-cycle distortion.
    wr = _linear_weights("rising", 35e-12)
    wf = _linear_weights("falling", 220e-12)
    res = solve_ibis_prbs_eye(
        driver,
        bit_rate_gbps=1.0,
        n_bits=40,
        warmup_bits=5,
        z0_ohm=50.0,
        delay_s=0.3e-9,
        load_ohm=50.0,
        line_model="bergeron",
        samples_per_ui=32,
        w_rise=wr,
        w_fall=wf,
    )
    assert abs(res["duty_cycle_distortion_ps"]) > 5.0
    assert res["max_kcl_residual_a"] < 1e-9


def test_ibis_prbs_eye_board_demo():
    board = load_board(demo_board_path())
    routed = [n for n in sorted({t.net for t in board.traces if t.net}) if board.traces_on_net(n)]
    assert routed
    doc = parse_ibis(_MATCHED_CMOS_50)
    res = solve_board_ibis_prbs_eye(
        board,
        routed[0],
        doc,
        model_name="CMOS_Z",
        bit_rate_gbps=0.5,
        n_bits=24,
        warmup_bits=4,
        line_model="bergeron",
        load_ohm=50.0,
        samples_per_ui=16,
    )
    assert res["net"] == routed[0]
    assert res["max_kcl_residual_a"] < 1e-8
    assert res["folded_uis"] > 0
