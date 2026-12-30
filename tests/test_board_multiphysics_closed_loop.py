"""Unit tests for real-board end-to-end closed-loop multiphysics pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.solvers.board_multiphysics_closed_loop import (
    run_board_multiphysics_closed_loop,
)


@pytest.mark.parametrize(
    "fixture_rel",
    [
        "tests/fixtures/public/mini_2layer.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
    ],
)
def test_real_board_closed_loop_fixtures(fixture_rel: str) -> None:
    from eprjphys.adapters import load_board

    p = Path(fixture_rel)
    if not p.exists():
        pytest.skip(f"{fixture_rel} not found")
    res = run_board_multiphysics_closed_loop(load_board(p))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["board_thickness_mm"] > 0.0
    assert res["pdn_f1_mhz"] > 0.0
    assert res["via_delta_r_elec_pct"] > 0.0
    assert res["all_conservation_passed"] is True
    assert len(res["actions"]) == 2
