"""Tests for nonlinear IBIS multi-drop T-branch and fly-by transient solver."""

from __future__ import annotations

import numpy as np
import pytest

from eprjphys.solvers.ibis_multidrop import (
    DropReceiver,
    TLineBranch,
    solve_ibis_flyby_transient,
    solve_ibis_tbranch_transient,
)
from eprjphys.solvers.ibis_transient import solve_ibis_transient

_CMOS_IBS = """
[IBIS Ver] 7.2
[File Name] md_cmos.ibs
[Component] DRV
[Package]
R_pkg   0.0    0.0    0.0
L_pkg   0.0nH  0.0nH  0.0nH
C_pkg   0.0pF  0.0pF  0.0pF
[Pin] signal_name model_name R_pin L_pin C_pin
1     SIG         CMOS_50    NA    NA    NA

[Model] CMOS_50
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
 4.0  0.2666666667 -0.24 -0.32
[Ramp]
dV/dt_r 1.8/0.15n  1.5/0.2n  2.0/0.1n
dV/dt_f 1.8/0.15n  1.5/0.2n  2.0/0.1n
R_load  50ohm
"""


def test_tbranch_single_matched_matches_point_to_point() -> None:
    tb = solve_ibis_tbranch_transient(
        _CMOS_IBS,
        trunk=TLineBranch("trk", z0_ohm=50.0, delay_s=0.3e-9),
        branches=[
            (TLineBranch("br1", z0_ohm=50.0, delay_s=0.2e-9), DropReceiver("RX1", 50.0, 0.0, 0.0))
        ],
        edge="rising",
        dt_s=0.01e-9,
        t_stop_s=2.5e-9,
    )
    p2p = solve_ibis_transient(
        _CMOS_IBS,
        edge="rising",
        z0_ohm=50.0,
        delay_s=0.5e-9,
        load_ohm=50.0,
        load_v=0.0,
        dt_s=0.01e-9,
        t_stop_s=2.5e-9,
        t_pre_s=0.0,
    )
    v_tb = np.asarray(tb["branches"][0]["v_rx_v"])
    v_p2p = np.interp(
        np.asarray(tb["times_s"]),
        np.asarray(p2p["times_ns"]) * 1.0e-9,
        np.asarray(p2p["v_rx_v"]),
    )
    assert float(np.max(np.abs(v_tb - v_p2p))) < 1.0e-12


def test_symmetric_tbranch_identical_and_series_r_damps_ringing() -> None:
    sym = solve_ibis_tbranch_transient(
        _CMOS_IBS,
        trunk=TLineBranch("trk", 50.0, 0.25e-9),
        branches=[
            (TLineBranch("b1", 50.0, 0.20e-9), DropReceiver("RX1", 1e6, 0.0, 2.0)),
            (TLineBranch("b2", 50.0, 0.20e-9), DropReceiver("RX2", 1e6, 0.0, 2.0)),
        ],
        series_r_ohm=0.0,
        dt_s=0.01e-9,
        t_stop_s=3.5e-9,
    )
    v1 = np.asarray(sym["branches"][0]["v_rx_v"])
    v2 = np.asarray(sym["branches"][1]["v_rx_v"])
    assert np.allclose(v1, v2, atol=1.0e-12)

    damped = solve_ibis_tbranch_transient(
        _CMOS_IBS,
        trunk=TLineBranch("trk", 50.0, 0.25e-9),
        branches=[
            (TLineBranch("b1", 50.0, 0.20e-9), DropReceiver("RX1", 1e6, 0.0, 2.0)),
            (TLineBranch("b2", 50.0, 0.20e-9), DropReceiver("RX2", 1e6, 0.0, 2.0)),
        ],
        series_r_ohm=33.0,
        dt_s=0.01e-9,
        t_stop_s=3.5e-9,
    )
    assert float(np.max(damped["branches"][0]["v_rx_v"])) < float(np.max(v1))


def test_flyby_sequential_delays_and_odt_damping() -> None:
    segs = [
        TLineBranch("s0", 50.0, 0.30e-9),
        TLineBranch("s1", 50.0, 0.25e-9),
        TLineBranch("s2", 50.0, 0.25e-9),
    ]
    unterm = solve_ibis_flyby_transient(
        _CMOS_IBS,
        segments=segs,
        drops=[
            DropReceiver("D0", 1e6, 0.0, 1.5),
            DropReceiver("D1", 1e6, 0.0, 1.5),
            DropReceiver("D2", 1e6, 0.0, 1.5),
        ],
        dt_s=0.01e-9,
        t_stop_s=4.5e-9,
    )
    # Arrival (50% crossing) strictly increases along the daisy chain.
    t_arr = []
    times = np.asarray(unterm["times_s"])
    for d in unterm["drops"]:
        v = np.asarray(d["v_rx_v"])
        idx = int(np.argmax(v >= 1.5))
        t_arr.append(float(times[idx]))
    assert t_arr[0] < t_arr[1] < t_arr[2]

    odt = solve_ibis_flyby_transient(
        _CMOS_IBS,
        segments=segs,
        drops=[
            DropReceiver("D0", 1e6, 0.0, 1.5),
            DropReceiver("D1", 1e6, 0.0, 1.5),
            DropReceiver("D2", 50.0, 1.5, 1.5),
        ],
        dt_s=0.01e-9,
        t_stop_s=4.5e-9,
    )
    peak_unterm = float(np.max(unterm["drops"][2]["v_rx_v"]))
    peak_odt = float(np.max(odt["drops"][2]["v_rx_v"]))
    assert peak_odt < peak_unterm


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="at least one"):
        solve_ibis_tbranch_transient(_CMOS_IBS, trunk=TLineBranch("t"), branches=[])
    with pytest.raises(ValueError, match="equal length"):
        solve_ibis_flyby_transient(_CMOS_IBS, segments=[TLineBranch("s0")], drops=[])
