"""Independent benchmarks and regressions for nonlinear time-domain IBIS solver."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_static import solve_ibis_dc_operating_point
from eprjphys.solvers.ibis_transient import (
    SwitchingWeights,
    extract_ibis_switching_weights,
    solve_board_ibis_transient,
    solve_ibis_transient,
)
from eprjphys.solvers.si_line_rlgc import LineSpec
from eprjphys.solvers.si_route import Lane

_LINEAR_CMOS_IBS = """
[IBIS Ver] 7.2
[File Name] linear_cmos.ibs
[Component] DRV_IC
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     SIG         CMOS_15    NA    NA    NA

[Model] CMOS_15
Model_type Output
C_comp  0.0pF  0.0pF  0.0pF
[Voltage Range] 3.0V 2.7V 3.3V
[Pullup]
-1.0  0.0666666667  0.06  0.08
 0.0  0.0           0.0   0.0
 3.0 -0.2          -0.18 -0.24
 4.0 -0.2666666667 -0.24 -0.32
[Pulldown]
-1.0 -0.0666666667 -0.06 -0.08
 0.0  0.0           0.0   0.0
 3.0  0.2           0.18  0.24
 4.0  0.2666666667  0.24  0.32
[Ramp]
dV/dt_r 1.8/0.1n  1.5/0.15n  2.0/0.08n
dV/dt_f 1.8/0.1n  1.5/0.15n  2.0/0.08n
R_load  50ohm
"""

_DUAL_VT_IBS = """
[IBIS Ver] 7.2
[File Name] dual_vt.ibs
[Component] U1
[Package]
R_pkg   0.2    0.1    0.3
L_pkg   1.0nH  0.8nH  1.2nH
C_pkg   0.5pF  0.3pF  0.7pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     DQ0         IO_FAST    NA    NA    NA
[Model] IO_FAST
Model_type I/O
Vinh  2.0
Vinl  0.8
C_comp  0.5pF  0.3pF  0.7pF
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
-1.0  0.04  0.03  0.05
 0.0  0.0   0.0   0.0
 1.65 -0.055 -0.045 -0.065
 3.3 -0.095 -0.075 -0.115
 4.3 -0.125 -0.100 -0.150
[Pulldown]
-1.0 -0.04 -0.03 -0.05
 0.0  0.0   0.0   0.0
 1.65 0.055 0.045 0.065
 3.3  0.095 0.075 0.115
 4.3  0.125 0.100 0.150
[POWER Clamp]
-1.0  0.20  0.18  0.22
-0.6  0.02  0.01  0.03
 0.0  0.0   0.0   0.0
 3.3  0.0   0.0   0.0
[GND Clamp]
-1.0 -0.20 -0.18 -0.22
-0.6 -0.02 -0.01 -0.03
 0.0  0.0   0.0   0.0
 3.3  0.0   0.0   0.0
[Ramp]
dV/dt_r 1.98/0.3n  1.8/0.4n  2.16/0.25n
dV/dt_f 1.98/0.3n  1.8/0.4n  2.16/0.25n
R_load  50ohm
[Rising Waveform]
R_fixture 50
V_fixture 0.0
0.00n  0.000  0.000  0.000
0.10n  0.220  0.180  0.260
0.20n  0.760  0.650  0.880
0.30n  1.320  1.150  1.480
0.40n  1.720  1.520  1.900
0.60n  1.960  1.760  2.160
1.00n  2.010  1.810  2.210
[Rising Waveform]
R_fixture 50
V_fixture 3.3
0.00n  1.290  1.190  1.390
0.10n  1.510  1.380  1.650
0.20n  2.050  1.880  2.220
0.30n  2.620  2.420  2.800
0.40n  3.020  2.820  3.190
0.60n  3.250  2.960  3.540
1.00n  3.300  3.000  3.600
[Falling Waveform]
R_fixture 50
V_fixture 3.3
0.00n  3.300  3.000  3.600
0.10n  3.050  2.780  3.320
0.20n  2.520  2.280  2.750
0.30n  1.950  1.750  2.150
0.40n  1.550  1.400  1.720
0.60n  1.330  1.220  1.440
1.00n  1.290  1.190  1.390
[Falling Waveform]
R_fixture 50
V_fixture 0.0
0.00n  2.010  1.810  2.210
0.10n  1.770  1.600  1.950
0.20n  1.240  1.120  1.380
0.30n  0.680  0.600  0.760
0.40n  0.280  0.250  0.320
0.60n  0.040  0.040  0.050
1.00n  0.000  0.000  0.000
"""

_RX_CLAMP_IBS = """
[IBIS Ver] 7.2
[Component] RX_IC
[Model] RX_CLAMP
Model_type Input
C_comp  0.8pF  0.6pF  1.0pF
[Voltage Range] 3.3V 3.0V 3.6V
[POWER Clamp]
-1.5  0.80  0.70  0.90
-0.7  0.08  0.06  0.10
-0.4  0.00  0.00  0.00
 0.0  0.00  0.00  0.00
 3.3  0.00  0.00  0.00
[GND Clamp]
-1.5 -0.80 -0.70 -0.90
-0.7 -0.08 -0.06 -0.10
-0.4  0.00  0.00  0.00
 0.0  0.00  0.00  0.00
 3.3  0.00  0.00  0.00
"""


def test_bergeron_exact_lattice_reflection_plateaus():
    """Compare lossless Bergeron solver to exact analytical bounce-diagram formula."""
    doc = parse_ibis(_LINEAR_CMOS_IBS)
    driver = doc.resolve_model("CMOS_15")[0]
    v_dd = 3.0
    r_s = 15.0
    z0 = 50.0
    r_l = 1000.0
    t_d = 0.5e-9
    dt = 0.01e-9  # exact integer divisor: t_d / dt = 50

    gamma_s = (r_s - z0) / (r_s + z0)
    gamma_l = (r_l - z0) / (r_l + z0)
    v_inc = v_dd * z0 / (r_s + z0)

    # Ideal step from (0,1) to (1,0) over 1 ps (much faster than t_d = 500 ps).
    sw = SwitchingWeights(
        times_s=np.array([0.0, 1e-12]),
        k_pullup=np.array([0.0, 1.0]),
        k_pulldown=np.array([1.0, 0.0]),
        edge="rising",
        corner="typ",
        extraction_mode="dual_waveform",
        fixture_reproduction_max_err_v=0.0,
    )
    res = solve_ibis_transient(
        driver,
        edge="rising",
        corner="typ",
        z0_ohm=z0,
        delay_s=t_d,
        series_r_ohm=0.0,
        load_ohm=r_l,
        load_v=0.0,
        switching_weights=sw,
        dt_s=dt,
        t_pre_s=0.1e-9,
        t_stop_s=4.5e-9,
    )
    ts = np.asarray(res["times_ns"])
    vrx = np.asarray(res["v_rx_v"])

    # Exact receiver plateau after k round trips: v_inc * (1 + gamma_l) * sum_{m=0..k} (gs*gl)^m
    for k in range(4):
        t_sample_ns = 0.1 + (2 * k + 1.5) * 0.5
        idx = int(np.argmin(np.abs(ts - t_sample_ns)))
        expected = v_inc * (1.0 + gamma_l) * sum((gamma_s * gamma_l) ** m for m in range(k + 1))
        assert math.isclose(vrx[idx], expected, abs_tol=1e-7), (
            f"Bounce {k}: got {vrx[idx]:.9f} V, expected {expected:.9f} V"
        )

    assert res["max_kcl_residual_a"] < 1e-10
    # Exact analytical overshoot: (50/65)*(2000/1050)/(1000/1015) - 1 = 48.7179487%
    assert math.isclose(res["metrics"]["overshoot_pct"], 48.71794871794873, abs_tol=1e-4)
    assert res["metrics"]["risk_level"] == "fail"
    assert res["metrics"]["recommended_series_r_ohm"] == pytest.approx(35.0, abs=0.5)


def test_dual_fixture_vt_extraction_and_self_consistency():
    doc = parse_ibis(_DUAL_VT_IBS)
    driver = doc.resolve_model("IO_FAST")[0]

    for edge in ("rising", "falling"):
        weights = extract_ibis_switching_weights(driver, edge, "typ", n_samples=101)
        assert weights.extraction_mode == "dual_waveform"
        assert weights.fixture_reproduction_max_err_v < 0.15  # smooth synthetic curves
        assert np.all((weights.k_pullup >= 0.0) & (weights.k_pullup <= 1.0))
        assert np.all((weights.k_pulldown >= 0.0) & (weights.k_pulldown <= 1.0))

    # Build a synthetic physically exact dual-fixture pair from known (K_u, K_d) -> err < 1 mV.
    from eprjphys.solvers.ibis_parser import CornerTriple, WaveformTable
    from eprjphys.solvers.ibis_transient import _simulate_fixture_forward

    ts = np.linspace(0.0, 1.0e-9, 101)
    u = ts / 1.0e-9
    ku_true = np.sin(0.5 * math.pi * u) ** 2
    kd_true = 1.0 - ku_true
    c_comp = float(driver.effective_c_comp_f("typ") or 0.0)
    v1 = _simulate_fixture_forward(driver, "typ", ts, ku_true, kd_true, 50.0, 0.0, c_comp, 0.0)
    v2 = _simulate_fixture_forward(driver, "typ", ts, ku_true, kd_true, 50.0, 3.3, c_comp, 1.35)
    wf1 = WaveformTable(
        kind="rising",
        r_fixture_ohm=50.0,
        v_fixture=CornerTriple(0.0, 0.0, 0.0),
        times_s=tuple(ts.tolist()),
        v_typ=tuple(v1.tolist()),
        v_min=tuple(v1.tolist()),
        v_max=tuple(v1.tolist()),
    )
    wf2 = WaveformTable(
        kind="rising",
        r_fixture_ohm=50.0,
        v_fixture=CornerTriple(3.3, 3.3, 3.3),
        times_s=tuple(ts.tolist()),
        v_typ=tuple(v2.tolist()),
        v_min=tuple(v2.tolist()),
        v_max=tuple(v2.tolist()),
    )
    from dataclasses import replace

    exact_driver = replace(driver, rising_waveforms=(wf1, wf2))
    w_exact = extract_ibis_switching_weights(exact_driver, "rising", "typ", n_samples=101)
    assert w_exact.extraction_mode == "dual_waveform"
    assert w_exact.fixture_reproduction_max_err_v < 5e-3


def test_dc_equilibrium_agreement_and_series_damping():
    doc = parse_ibis(_DUAL_VT_IBS)
    driver = doc.resolve_model("IO_FAST")[0]
    dc = solve_ibis_dc_operating_point(
        driver, corner="typ", load_ohm=100.0, load_v=0.0, series_r_ohm=0.2
    )

    unmatched = solve_ibis_transient(
        doc,
        edge="rising",
        corner="typ",
        z0_ohm=50.0,
        delay_s=0.4e-9,
        series_r_ohm=0.0,
        load_ohm=100.0,
        load_v=0.0,
        r_pkg_ohm=0.2,
        l_pkg_h=1.0e-9,
        c_pkg_f=0.5e-12,
        t_stop_s=10.0e-9,
    )
    assert math.isclose(unmatched["v_rx_v"][0], dc["v_rx_ol_v"], abs_tol=1e-5)
    assert math.isclose(unmatched["v_rx_v"][-1], dc["v_rx_oh_v"], abs_tol=5e-3)
    assert unmatched["max_kcl_residual_a"] < 1e-10
    assert unmatched["provenance"]["conservation"]["passed"] is True

    # Adding series source termination reduces overshoot vs unmatched case.
    matched = solve_ibis_transient(
        doc,
        edge="rising",
        corner="typ",
        z0_ohm=50.0,
        delay_s=0.4e-9,
        series_r_ohm=25.0,
        load_ohm=100.0,
        load_v=0.0,
        r_pkg_ohm=0.2,
        l_pkg_h=1.0e-9,
        c_pkg_f=0.5e-12,
        t_stop_s=10.0e-9,
    )
    assert matched["metrics"]["overshoot_v"] < unmatched["metrics"]["overshoot_v"]


def test_receiver_clamp_limits_overshoot_and_rlgc_timestep_convergence():
    driver_doc = parse_ibis(_LINEAR_CMOS_IBS)
    rx_doc = parse_ibis(_RX_CLAMP_IBS)

    no_clamp = solve_ibis_transient(
        driver_doc,
        edge="rising",
        z0_ohm=50.0,
        delay_s=0.5e-9,
        load_ohm=1e6,
        t_stop_s=4.0e-9,
    )
    with_clamp = solve_ibis_transient(
        driver_doc,
        edge="rising",
        z0_ohm=50.0,
        delay_s=0.5e-9,
        load_ohm=1e6,
        receiver_model=rx_doc,
        t_stop_s=4.0e-9,
    )
    assert with_clamp["metrics"]["v_peak_max_v"] < no_clamp["metrics"]["v_peak_max_v"] - 0.1
    assert with_clamp["peak_rx_clamp_ma"] > 1.0
    assert with_clamp["max_kcl_residual_a"] < 1e-10

    # Lossy RLGC ladder drops steady-state V_OH due to DC resistance.
    rlgc = solve_ibis_transient(
        driver_doc,
        edge="rising",
        z0_ohm=50.0,
        delay_s=0.3e-9,
        line_r_dc_ohm=5.0,
        load_ohm=100.0,
        line_model="rlgc",
        rlgc_sections=12,
        t_stop_s=6.0e-9,
    )
    expected_voh = 3.0 * 100.0 / (15.0 + 5.0 + 100.0)
    assert math.isclose(rlgc["v_rx_v"][-1], expected_voh, abs_tol=1e-4)
    assert rlgc["max_kcl_residual_a"] < 1e-10


def test_ramp_fallback_and_board_lane_time_step_check():
    doc = parse_ibis(_LINEAR_CMOS_IBS)
    lane = Lane(
        nets=["SIG"],
        modes=[[("line", LineSpec(length_mm=80.0, z0_ohm=50.0, eps_eff=3.6, width_mm=0.2))]],
        skew_ps=0.0,
        vias=[],
        route=["SIG"],
        warnings=[],
    )
    res = solve_board_ibis_transient(
        None,
        "SIG",
        doc,
        edge="rising",
        corner="typ",
        line_model="bergeron",
        load_ohm=1e6,
        time_step_check=True,
        lane=lane,
    )
    assert res["extraction_mode"] == "ramp_fallback"
    assert res["provenance"]["confidence_level"] == "screen_only"
    assert res["time_step_check"] is not None
    assert res["provenance"]["conservation"]["passed"] is True

    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.si_route import build_lane

    board = load_board(demo_board_path())
    chosen = None
    for net_name in sorted({t.net for t in board.traces if t.net}):
        try:
            ln = build_lane(board, net_name)
            if len(ln.nets) == 1 and len(ln.modes) == 1 and ln.sections is None:
                chosen = (net_name, ln)
                break
        except Exception:
            continue
    assert chosen is not None
    net_name, ln = chosen
    board_res = solve_board_ibis_transient(
        board, net_name, doc, edge="rising", corner="typ", lane=ln
    )
    assert board_res["net"] == net_name
    assert board_res["provenance"]["conservation"]["passed"] is True
