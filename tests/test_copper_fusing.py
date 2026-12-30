"""Analytical verification tests for Onderdonk fusing and IPC-2152 current derating."""

from __future__ import annotations

import math

import pytest

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.copper_fusing import (
    board_fusing_and_ampacity_audit,
    generate_copper_current_derating_curve,
    i2t_withstand_a2s,
    ipc2152_trace_ampacity_a,
    onderdonk_fusing_current_a,
    onderdonk_fusing_time_s,
)


def test_onderdonk_inverse_and_i2t_invariance() -> None:
    area_mm2 = 0.035  # 1 mm x 35 um
    i2t_ref = i2t_withstand_a2s(area_mm2, ambient_c=25.0)
    for t_s in (1.0e-4, 1.0e-3, 1.0e-2, 1.0e-1, 1.0):
        i_f = onderdonk_fusing_current_a(area_mm2, t_s, ambient_c=25.0)
        assert math.isclose(onderdonk_fusing_time_s(area_mm2, i_f, ambient_c=25.0), t_s,
                            rel_tol=1.0e-12)
        assert math.isclose(i_f * i_f * t_s, i2t_ref, rel_tol=1.0e-12)

    i_10ms = onderdonk_fusing_current_a(area_mm2, 0.01, ambient_c=25.0)
    i_1ms = onderdonk_fusing_current_a(area_mm2, 0.001, ambient_c=25.0)
    assert math.isclose(i_1ms, math.sqrt(10.0) * i_10ms, rel_tol=1.0e-12)
    assert math.isclose(i_10ms, 101.05180190149308, rel_tol=1.0e-6)


def test_ipc2152_derating_curve_and_layer_factor() -> None:
    ext_a = ipc2152_trace_ampacity_a(1.0, 0.035, delta_t_k=20.0, internal=False)
    int_a = ipc2152_trace_ampacity_a(1.0, 0.035, delta_t_k=20.0, internal=True)
    assert math.isclose(ext_a, 2.0 * int_a, rel_tol=1.0e-12)

    curve = generate_copper_current_derating_curve(1.0, 0.035, max_temp_c=105.0)
    amps = [row["ampacity_a"] for row in curve["ambient_derating"]]
    assert all(a > b for a, b in zip(amps[:-1], amps[1:], strict=True))
    assert amps[-1] == 0.0
    assert curve["confidence_level"] == "screen_only"


def test_board_fusing_and_ampacity_audit_real_demo_board() -> None:
    board = load_board(demo_board_path())
    res = board_fusing_and_ampacity_audit(
        board, {"+5V": 5.0, "3V3": 40.0}, fault_duration_s=0.05, ambient_c=25.0
    )
    by_net = {r["net"]: r for r in res["results"]}
    assert by_net["+5V"]["passed"] is True
    assert by_net["3V3"]["passed"] is False
    assert res["violation_count"] == 1
    assert res["passed"] is False


def test_copper_fusing_validation_guards() -> None:
    with pytest.raises(ValueError):
        onderdonk_fusing_current_a(-0.1, 0.01)
    with pytest.raises(ValueError):
        onderdonk_fusing_current_a(0.035, 0.01, ambient_c=1200.0)
