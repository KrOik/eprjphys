"""Tests for 3D FVM bolted clamping pressure map contact stack."""

from __future__ import annotations

from eprjphys.solvers.step_contact_bolted_pressure_map import (
    BoltedPressureMapSpec,
    solve_bolted_pressure_map_3d,
)


def test_bolted_pressure_map_flux_and_torque_benefit() -> None:
    res = solve_bolted_pressure_map_3d(BoltedPressureMapSpec())
    assert res["max_flux_err_rel"] < 1e-12
    assert res["t_j_high_torque_c"] < res["t_j_low_torque_c"]
    assert res["torque_benefit_k"] > 0.0
    assert res["provenance"]["conservation"]["passed"] is True
