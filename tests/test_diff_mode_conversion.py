"""Exact analytical benchmarks for differential-pair mixed-mode S_cd21/S_dc21 conversion."""

from __future__ import annotations

import math

import numpy as np

from eprjphys.core.ir import BoardGeometry, BoardOutline, StackupLayer, TraceSegment
from eprjphys.solvers.diff_mode_conversion import (
    board_diff_pair_mode_conversion,
    solve_diff_mode_conversion,
)


def test_zero_skew_zero_conversion_and_passivity():
    f_hz = np.linspace(1e8, 1e10, 40)
    res = solve_diff_mode_conversion(f_hz, skew_ps=0.0, cap_mismatch_ff=0.0)
    assert res["max_s_cd21_db"] < -200.0
    assert res["max_passivity_sv"] <= 1.0 + 1e-12
    assert res["max_reciprocity_err"] < 1e-12
    assert res["exceeds_limit"] is False


def test_lossless_skew_exact_sin_cos_identity():
    """Exact identity: |S_cd21| = |sin(pi*f*skew)|, |S_dd21| = |cos(pi*f*skew)|."""
    f_hz = np.linspace(1e8, 2e10, 50)
    skew_ps = 25.0
    skew_s = skew_ps * 1e-12
    res = solve_diff_mode_conversion(
        f_hz,
        z_diff_ohm=100.0,
        z_comm_ohm=25.0,
        skew_ps=skew_ps,
        cap_mismatch_ff=0.0,
    )
    expected_cd = np.abs(np.sin(math.pi * f_hz * skew_s))
    expected_dd = np.abs(np.cos(math.pi * f_hz * skew_s))
    cd = np.asarray(res["s_cd21_mag"])
    dd = np.asarray(res["s_dd21_mag"])
    assert np.max(np.abs(cd - expected_cd)) < 1e-12
    assert np.max(np.abs(dd - expected_dd)) < 1e-12
    assert np.max(np.abs(cd * cd + dd * dd - 1.0)) < 1e-12
    assert res["max_passivity_sv"] <= 1.0 + 1e-12
    assert res["max_reciprocity_err"] < 1e-12


def test_cap_mismatch_breaks_symmetry_and_stays_passive():
    f_hz = np.linspace(1e8, 1e10, 40)
    res = solve_diff_mode_conversion(f_hz, skew_ps=0.0, cap_mismatch_ff=150.0)
    assert res["max_s_cd21_db"] > -40.0
    assert res["max_passivity_sv"] <= 1.0 + 1e-12
    assert res["max_reciprocity_err"] < 1e-12


def test_board_diff_pair_mode_conversion_detects_skew():
    stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6, material="copper"),
        StackupLayer(
            name="Diel1", index=1, kind="dielectric", thickness_m=0.2e-3, material="fr4",
            permittivity=4.2,
        ),
        StackupLayer(
            name="BottomLayer", index=2, kind="copper", thickness_m=35e-6, material="copper"
        ),
    ]
    board = BoardGeometry(
        name="skewed_diff",
        stackup=stackup,
        outline=BoardOutline(exterior_mm=[(0, 0), (80, 0), (80, 20), (0, 20)]),
        traces=[
            TraceSegment(net="DP", layer="TopLayer", start_mm=(0, 8), end_mm=(56, 8), width_mm=0.2),
            TraceSegment(net="DN", layer="TopLayer", start_mm=(0, 9), end_mm=(50, 9), width_mm=0.2),
        ],
    )
    res = board_diff_pair_mode_conversion(
        board, "DP", "DN", f_max_hz=5e9, n_points=50, s_cd21_limit_db=-20.0
    )
    assert math.isclose(res["delta_length_mm"], 6.0, abs_tol=1e-9)
    assert res["skew_ps"] > 20.0
    assert res["exceeds_limit"] is True
    assert res["max_passivity_sv"] <= 1.0 + 1e-10
