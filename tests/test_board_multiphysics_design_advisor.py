"""Tests for closed-loop multiphysics PCB design-improvement optimizer."""

from __future__ import annotations

from eprjphys.solvers.board_multiphysics_design_advisor import (
    DesignAdvisorSpec,
    solve_design_advisor_loop,
)


def test_design_advisor_closes_violations_and_checks_sensitivity() -> None:
    res = solve_design_advisor_loop(DesignAdvisorSpec())
    assert res["initial_passed"] is False
    assert res["final_passed"] is True
    assert res["sens_err_rel"] < 1e-6
    assert len(res["actions"]) >= 1
    assert res["confidence_level"] == "screen_only"
    assert res["provenance"]["conservation"]["passed"] is True
