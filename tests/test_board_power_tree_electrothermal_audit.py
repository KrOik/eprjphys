"""Unit tests for real-board Buck loss -> 3D nonlinear thermal & via fix audit."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.solvers.board_power_tree_electrothermal_audit import (
    run_board_power_tree_audit,
)


@pytest.mark.parametrize(
    "fixture_rel",
    [
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        "tests/fixtures/public/mini_4layer.eprj3",
    ],
)
def test_board_power_tree_audit_real_fixtures(fixture_rel: str) -> None:
    from eprjphys.adapters import load_board

    p = Path(fixture_rel)
    if not p.exists():
        pytest.skip(f"{fixture_rel} not found")
    res = run_board_power_tree_audit(load_board(p))
    assert res["model_basis"] == "numerical"
    assert res["confidence_level"] == "verified"
    assert res["buck_loss_w"] > 0.0
    assert res["board_t_peak_c"] > 25.0
    assert res["board_energy_err_rel"] < 1e-12
    assert res["all_conservation_passed"] is True
