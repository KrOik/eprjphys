"""Tests for IPC-7525 SMT stencil aperture ratios and QFN EPAD window-pane solver."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.stencil_dfm import (
    board_stencil_dfm_audit,
    design_epad_window_pane,
    evaluate_stencil_aperture,
)


def test_ipc7525_rect_exact_formulas() -> None:
    # 0.25 mm x 1.2 mm fine-pitch QFP pad on 0.12 mm stencil.
    res = evaluate_stencil_aperture(0.25, 1.2, 0.12, shape="rect")
    expected_ar = (0.25 * 1.2) / (2.0 * (0.25 + 1.2) * 0.12)
    expected_asp = 0.25 / 0.12
    assert math.isclose(res["area_ratio"], expected_ar, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(res["aspect_ratio"], expected_asp, rel_tol=0.0, abs_tol=1e-12)
    assert res["ar_passed"] is True
    assert res["asp_passed"] is True
    assert res["passed"] is True


def test_ipc7525_circle_exact_and_thickness_step_down() -> None:
    # 0.25 mm BGA circular aperture fails AR >= 0.66 at 0.12 mm, passes at 0.08 mm.
    fail_res = evaluate_stencil_aperture(0.25, 0.25, 0.12, shape="circle")
    assert math.isclose(fail_res["area_ratio"], 0.25 / (4.0 * 0.12), rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(fail_res["aspect_ratio"], 0.25 / 0.12, rel_tol=0.0, abs_tol=1e-12)
    assert fail_res["ar_passed"] is False
    assert fail_res["passed"] is False

    pass_res = evaluate_stencil_aperture(0.25, 0.25, 0.08, shape="circle")
    assert math.isclose(pass_res["area_ratio"], 0.25 / (4.0 * 0.08), rel_tol=0.0, abs_tol=1e-12)
    assert pass_res["passed"] is True


def test_rounded_rect_reduces_to_rect_at_zero_radius() -> None:
    rect = evaluate_stencil_aperture(0.4, 0.8, 0.12, shape="rect")
    rrect = evaluate_stencil_aperture(0.4, 0.8, 0.12, shape="rounded_rect", corner_radius_mm=0.0)
    assert math.isclose(rrect["area_ratio"], rect["area_ratio"], abs_tol=1e-12)
    assert math.isclose(rrect["aspect_ratio"], rect["aspect_ratio"], abs_tol=1e-12)


def test_rounded_rect_invalid_radius_raises() -> None:
    with pytest.raises(ValueError, match="corner_radius_mm"):
        evaluate_stencil_aperture(0.4, 0.8, 0.12, shape="rounded_rect", corner_radius_mm=0.25)


def test_epad_window_pane_design_4p5x4p5() -> None:
    res = design_epad_window_pane(4.5, 4.5, stencil_thickness_mm=0.12, target_coverage_pct=65.0)
    rec = res["recommended"]
    assert rec["pane_count"] >= 4
    assert 50.0 <= rec["coverage_pct"] <= 80.0
    assert rec["area_ratio"] >= 0.66
    assert rec["aspect_ratio"] >= 1.50
    assert rec["web_x_mm"] >= 0.30 - 1e-12
    assert rec["web_y_mm"] >= 0.30 - 1e-12
    assert len(rec["panes_rel_mm"]) == rec["pane_count"]
    total_pane_area = sum(p["width_mm"] * p["height_mm"] for p in rec["panes_rel_mm"])
    assert math.isclose(total_pane_area / (4.5 * 4.5) * 100.0, rec["coverage_pct"], abs_tol=1e-9)


def test_board_stencil_dfm_audit_demo_board() -> None:
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path

    board = load_board(demo_board_path())
    res = board_stencil_dfm_audit(board, stencil_thickness_mm=0.12)
    assert res["smd_pad_count"] > 0
    assert res["pass_count"] + res["fail_count"] == res["smd_pad_count"]
    assert res["recommended_stencil_thickness_mm"] in (0.15, 0.12, 0.10, 0.08)
    assert res["confidence_level"] == "screen_only"
    assert len(res["thickness_sweep"]) == 4
