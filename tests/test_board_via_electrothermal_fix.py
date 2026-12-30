"""Unit tests for real-board & parametric via electro-thermal fix loop."""

from __future__ import annotations

import pytest

from eprjphys.solvers.board_via_electrothermal_fix import (
    ViaFixSpec,
    analyze_via_electrothermal_fix,
    board_audit_via_electrothermal_fix,
)


def test_via_fix_loop_improves_elec_and_thermal() -> None:
    res = analyze_via_electrothermal_fix(ViaFixSpec())
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["delta_r_elec_pct"] > 30.0
    assert res["delta_r_th_pct"] > 20.0
    assert res["delta_t_peak_c"] > 0.0
    assert res["hom_flux_err"] < 1e-11
    assert res["provenance"]["conservation"]["passed"] is True


def test_via_fix_parallel_vs_enlarge_monotonicity() -> None:
    few = analyze_via_electrothermal_fix(ViaFixSpec(n_vias=1, current_a=5.0))
    many = analyze_via_electrothermal_fix(ViaFixSpec(n_vias=6, current_a=5.0))
    assert many["baseline"]["r_elec_mohm"] < few["baseline"]["r_elec_mohm"]
    assert many["baseline"]["t_peak_c"] < few["baseline"]["t_peak_c"]


def test_via_fix_real_board_fixture() -> None:
    from pathlib import Path

    from eprjphys.adapters import load_board

    fixture = Path("tests/fixtures/public/mini_4layer.eprj3")
    if not fixture.exists():
        pytest.skip("mini_4layer.eprj3 fixture not found")
    board = load_board(fixture)
    res = board_audit_via_electrothermal_fix(board)
    assert res["board_thickness_mm"] > 0.0
    assert res["delta_r_elec_pct"] > 0.0
    assert res["hom_flux_err"] < 1e-11


def test_via_fix_invalid_inputs() -> None:
    with pytest.raises(ValueError):
        analyze_via_electrothermal_fix(ViaFixSpec(n_vias=0))
    with pytest.raises(ValueError):
        analyze_via_electrothermal_fix(ViaFixSpec(drill_mm=0.0))
