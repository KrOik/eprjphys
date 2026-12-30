"""Tests for real-board closed-loop 3D thermal redesign advisor."""

from __future__ import annotations

from eprjphys.services.board_thermal_redesign_advisor import (
    run_board_thermal_redesign_advisor,
)


def test_board_thermal_redesign_advisor_ranks_and_conserves() -> None:
    res = run_board_thermal_redesign_advisor(
        "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        nx=14,
        ny=14,
        power_w=3.0,
    )
    assert res["all_conservation_passed"] is True
    assert res["max_reduction_k"] > 0.0
    assert res["recommended_action"] == "combined_2oz_forced_air"
    drops = [c["delta_t_reduction_k"] for c in res["candidates"]]
    assert drops == sorted(drops, reverse=True)
    assert all(c["energy_err_rel"] < 1e-10 for c in res["candidates"])
