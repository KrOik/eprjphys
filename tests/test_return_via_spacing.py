"""Tests for high-speed return-path stitch-via spacing & cavity guard solver."""

from __future__ import annotations

import math

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.return_via_spacing import (
    board_return_via_spacing_audit,
    evaluate_stitch_via_spacing,
)


def test_stitch_via_inductance_and_spacing_scaling() -> None:
    far = evaluate_stitch_via_spacing(f_max_ghz=5.0, stitch_distance_mm=4.0, n_stitch_vias=1)
    near = evaluate_stitch_via_spacing(f_max_ghz=5.0, stitch_distance_mm=1.0, n_stitch_vias=1)
    n2 = evaluate_stitch_via_spacing(f_max_ghz=5.0, stitch_distance_mm=1.0, n_stitch_vias=2)
    n4 = evaluate_stitch_via_spacing(f_max_ghz=5.0, stitch_distance_mm=1.0, n_stitch_vias=4)

    assert far["matrix_spd"] and near["matrix_spd"] and n2["matrix_spd"] and n4["matrix_spd"]
    assert near["l_loop_nh"] < far["l_loop_nh"]
    assert n4["l_loop_nh"] < n2["l_loop_nh"] < near["l_loop_nh"]
    assert n4["f_3db_ghz"] > n2["f_3db_ghz"] > near["f_3db_ghz"] > far["f_3db_ghz"]

    hi_f = evaluate_stitch_via_spacing(f_max_ghz=10.0, er=4.3)
    assert math.isclose(hi_f["s_max_mm"], 0.5 * far["s_max_mm"], rel_tol=1e-12)
    hi_er = evaluate_stitch_via_spacing(f_max_ghz=5.0, er=4.3 * 4.0)
    assert math.isclose(hi_er["s_max_mm"], 0.5 * far["s_max_mm"], rel_tol=1e-12)
    assert far["confidence_level"] == "screen_only"


def test_board_return_via_spacing_audit_on_demo() -> None:
    board = load_board(demo_board_path())
    sample_net = next((v.net for v in board.vias if "GND" not in v.net.upper() and v.net), "+5V")
    res = board_return_via_spacing_audit(board, net=sample_net, f_max_ghz=5.0)
    assert res["confidence_level"] == "screen_only"
    assert res["limit_mm"] > 0.0
    assert res["signal_via_count"] == len(res["findings"])
