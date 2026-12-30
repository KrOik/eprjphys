"""Tests for real-board coupled multi-physics audit aggregator."""

from __future__ import annotations

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.board_multiphysics_audit import run_board_multiphysics_audit


def test_real_board_multiphysics_audit_explicit_and_auto() -> None:
    board = load_board(demo_board_path())

    explicit = run_board_multiphysics_audit(
        board, device_powers_w={"U1": 0.4, "LDO1": 0.3}, ambient_c=25.0, dx_mm=1.5
    )
    assert explicit["homogenization"]["k_xy_eff_w_mk"] >= explicit["homogenization"]["k_z_eff_w_mk"]
    assert 0.0 <= explicit["cu_balance_diff"] <= 1.0
    assert explicit["max_aspect_ratio"] >= 0.0
    assert explicit["thermal_coupling"] is not None
    assert explicit["thermal_coupling"]["max_superposition_err_k"] < 1e-10
    assert len(explicit["findings"]) == 4
    assert explicit["overall_status"] in ("ok", "warn", "risk")

    auto = run_board_multiphysics_audit(board, ambient_c=25.0, dx_mm=1.5)
    assert auto["thermal_coupling"] is not None
    assert auto["thermal_coupling"]["max_superposition_err_k"] < 1e-10
