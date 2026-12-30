"""Tests for coupled differential via-pair transition S-parameters & antipad optimizer."""

from __future__ import annotations

import math

import numpy as np
import pytest

from eprjphys.solvers.differential_via_pair import (
    C0,
    DiffViaPairSpec,
    assemble_via_partial_inductance_matrix,
    board_diff_via_pair_audit,
    evaluate_diff_via_sparams,
    extract_diff_via_lumped_rlc,
    optimize_diff_via_antipad,
)


def test_partial_inductance_matrix_spd_and_ground_stitching() -> None:
    s0 = DiffViaPairSpec(n_gnd_stitch_vias=0)
    s1 = DiffViaPairSpec(n_gnd_stitch_vias=1, gnd_stitch_radius_mm=1.0)
    s2 = DiffViaPairSpec(n_gnd_stitch_vias=2, gnd_stitch_radius_mm=1.0)
    s4 = DiffViaPairSpec(n_gnd_stitch_vias=4, gnd_stitch_radius_mm=1.0)
    s4_tight = DiffViaPairSpec(n_gnd_stitch_vias=4, gnd_stitch_radius_mm=0.7)

    l_mat = assemble_via_partial_inductance_matrix(s4)
    assert l_mat.shape == (6, 6)
    assert np.allclose(l_mat, l_mat.T, atol=1e-18)
    assert float(np.min(np.linalg.eigvalsh(l_mat))) > 0.0

    r0 = extract_diff_via_lumped_rlc(s0)
    r1 = extract_diff_via_lumped_rlc(s1)
    r2 = extract_diff_via_lumped_rlc(s2)
    r4 = extract_diff_via_lumped_rlc(s4)
    r4_tight = extract_diff_via_lumped_rlc(s4_tight)
    assert r4["l_matrix_spd"] is True
    # Closed-loop common-mode inductance drops strictly with more/closer return vias.
    assert r4["l_cm_nh"] < r2["l_cm_nh"] < r1["l_cm_nh"]
    assert r4_tight["l_cm_nh"] < r4["l_cm_nh"]
    # Symmetric flanking ground vias keep odd-mode differential loop inductance invariant.
    assert math.isclose(r4["l_odd_nh"], r0["l_odd_nh"], abs_tol=1e-12)


def test_passivity_stub_notch_and_backdrill_improvement() -> None:
    stub_spec = DiffViaPairSpec(stub_length_mm=1.2, er=4.0, antipad_mm=0.9)
    backdrill_spec = DiffViaPairSpec(stub_length_mm=0.1, er=4.0, antipad_mm=0.9)

    l_stub = extract_diff_via_lumped_rlc(stub_spec)
    expected_notch = C0 / (4.0 * 1.2e-3 * math.sqrt(4.0))
    assert math.isclose(l_stub["stub_notch_hz"], expected_notch, rel_tol=1e-12)

    r_stub = evaluate_diff_via_sparams(stub_spec, f_min_hz=1e8, f_max_hz=40e9, n_points=300)
    r_bd = evaluate_diff_via_sparams(backdrill_spec, f_min_hz=1e8, f_max_hz=40e9, n_points=300)
    assert r_stub["passivity_ok"] is True
    assert r_stub["confidence_level"] == "screen_only"
    assert r_bd["passivity_ok"] is True
    assert r_stub["max_power_sum"] <= 1.0 + 1e-9

    f_arr = np.asarray(r_stub["f_hz"])
    s21_arr = np.asarray(r_stub["s_dd21_db"])
    f_dip = float(f_arr[int(np.argmin(s21_arr))])
    assert 0.85 * expected_notch <= f_dip <= 1.15 * expected_notch
    assert r_bd["worst_s_dd21_db_in_band"] >= r_stub["worst_s_dd21_db_in_band"]


def test_antipad_optimizer_improves_or_matches_baseline() -> None:
    base = DiffViaPairSpec(antipad_mm=0.70, stub_length_mm=0.15)
    opt = optimize_diff_via_antipad(base, f_nyquist_hz=10.0e9)
    assert opt["recommended"] is not None
    s11_070 = opt["sweep"][0]["worst_s_dd11_db"]
    assert opt["recommended"]["worst_s_dd11_db"] <= s11_070 + 1e-12


def test_board_diff_via_pair_audit_synthetic_board() -> None:
    from types import SimpleNamespace

    board = SimpleNamespace(
        name="SyntheticDiff",
        stackup=[
            SimpleNamespace(kind="copper", thickness_m=35e-6),
            SimpleNamespace(kind="dielectric", thickness_m=1.2e-3),
            SimpleNamespace(kind="copper", thickness_m=35e-6),
        ],
        vias=[
            SimpleNamespace(net="DP+", x_mm=10.0, y_mm=10.0, drill_mm=0.25, pad_mm=0.45),
            SimpleNamespace(net="DP-", x_mm=10.8, y_mm=10.0, drill_mm=0.25, pad_mm=0.45),
            SimpleNamespace(net="GND", x_mm=10.4, y_mm=11.0, drill_mm=0.25, pad_mm=0.45),
            SimpleNamespace(net="GND", x_mm=10.4, y_mm=9.0, drill_mm=0.25, pad_mm=0.45),
        ],
    )
    res = board_diff_via_pair_audit(board, "DP+", "DP-")
    assert res["pair_count"] == 1
    assert res["pairs"][0]["n_gnd_stitch_vias"] == 2
    assert res["confidence_level"] == "screen_only"


def test_validation_guards() -> None:
    with pytest.raises(ValueError, match="antipad_mm must be > pad_mm"):
        DiffViaPairSpec(pad_mm=0.5, antipad_mm=0.4)
    with pytest.raises(ValueError, match="pitch_mm must be > drill_mm"):
        DiffViaPairSpec(pitch_mm=0.2, drill_mm=0.25)
