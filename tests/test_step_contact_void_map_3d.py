"""Tests for 3D TIM/solder void map thermal interface stack."""

from __future__ import annotations

from eprjphys.solvers.step_contact_void_map_3d import (
    StepVoidMap3DSpec,
    solve_step_void_map_3d,
)


def test_step_void_map_3d_flux_and_monotonicity() -> None:
    res = solve_step_void_map_3d(StepVoidMap3DSpec())
    assert res["max_flux_err_rel"] < 1e-12
    assert res["monotone"] is True
    assert res["t_j_0pct_c"] < res["t_j_20pct_c"] < res["t_j_40pct_c"]
    assert res["provenance"]["conservation"]["passed"] is True
