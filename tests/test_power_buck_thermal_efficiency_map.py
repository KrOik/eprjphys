"""Unit tests for 2D (I_load, f_sw) synchronous buck efficiency map."""

from __future__ import annotations

import pytest

from eprjphys.solvers.power_buck_thermal_efficiency_map import (
    BuckEffMapSpec,
    solve_buck_efficiency_map,
)


def test_buck_eff_map_ledger_and_optimum() -> None:
    res = solve_buck_efficiency_map(BuckEffMapSpec())
    assert res["max_ledger_err"] < 1e-13
    assert 80.0 < res["best_eff_pct"] < 100.0
    assert len(res["efficiency_grid_pct"]) == 4
    assert res["provenance"]["conservation"]["passed"] is True


def test_buck_eff_map_invalid() -> None:
    with pytest.raises(ValueError, match="v_in_v"):
        solve_buck_efficiency_map(BuckEffMapSpec(v_in_v=2.0, v_out_v=3.3))
