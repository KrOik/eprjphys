"""Unit tests for 2D geometric V-cycle multigrid Poisson solver."""

from __future__ import annotations

import pytest

from eprjphys.solvers.multigrid_geometric_2d_poisson import (
    Multigrid2DPoissonSpec,
    solve_multigrid_2d_poisson,
)


def test_multigrid_2d_poisson_mesh_independent_convergence() -> None:
    res = solve_multigrid_2d_poisson(Multigrid2DPoissonSpec())
    assert res["max_residual"] <= 2e-11
    assert res["max_factor"] < 0.25
    assert res["fine_err_inf"] < 1e-3
    assert res["provenance"]["conservation"]["passed"] is True
    # Cycle count stays essentially constant across 17x17, 33x33, 65x65!
    cycles = [lv["cycles"] for lv in res["levels"]]
    assert max(cycles) - min(cycles) <= 2


def test_multigrid_2d_poisson_invalid_levels() -> None:
    with pytest.raises(ValueError, match="2\\^k \\+ 1"):
        solve_multigrid_2d_poisson(Multigrid2DPoissonSpec(levels=(18,)))
    with pytest.raises(ValueError, match="non-empty"):
        solve_multigrid_2d_poisson(Multigrid2DPoissonSpec(levels=()))
