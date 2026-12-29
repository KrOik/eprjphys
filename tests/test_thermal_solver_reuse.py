"""Thermal operator reuse must not leak excitations or accept a loose final solve."""

import numpy as np
import pytest

from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    solve_coupled_electro_thermal_from_board,
)
from test_thermal_2r_integration import _make_board_with_ic_footprints


def test_native_cut_cells_reuse_thermal_factor_but_never_joule_power(monkeypatch):
    board = _make_board_with_ic_footprints()
    owner = CachedDiscretization(board, 1.0, 500_000)
    grid = owner.power_grid("VDD_3V3", True)
    assert grid.use_cut_cells
    built = []
    original = CachedThermalModel.from_specs

    def build(*args, **kwargs):
        model = original(*args, **kwargs)
        built.append(model)
        return model

    monkeypatch.setattr(CachedThermalModel, "from_specs", staticmethod(build))

    def run(current, watts=0.1, *, shared=True):
        return solve_coupled_electro_thermal_from_board(
            board,
            "VDD_3V3",
            source_refs=["U1"],
            sink_refs=["Q1"],
            total_current_a=current,
            dx_mm=1.0,
            dy_mm=1.0,
            discretization=grid if shared else None,
            heat_sources=[HeatSourceSpec("U1", "TopLayer", (10.0, 15.0, 2.0, 2.0), watts)],
        )

    low = run(1.0)
    factor = built[0]._lu_factor
    high = run(4.0)
    assert len(built) == 1 and factor is not None and built[0]._lu_factor is factor
    assert high.joule_power_w > low.joule_power_w
    changed = run(4.0, watts=0.25)
    assert len(built) == 2 and changed.peak_temp_c > high.peak_temp_c
    fresh = run(4.0, shared=False)
    assert high.converged and fresh.converged
    assert high.final_ir_result.max_ir_drop_v == pytest.approx(
        fresh.final_ir_result.max_ir_drop_v, abs=1e-11
    )
    np.testing.assert_allclose(
        high.thermal_result.temperature_c, fresh.thermal_result.temperature_c, atol=1e-8, rtol=0
    )


def test_small_rise_still_requires_final_linear_tolerance(monkeypatch):
    axis = np.arange(200, dtype=float)
    model = CachedThermalModel.from_specs(
        [ThermalLayerSpec("Top", 35e-6)],
        axis,
        axis,
        1.0,
        1.0,
        heat_sources=[HeatSourceSpec("U1", "Top", (100.0, 100.0), 1e-10)],
    )
    calls = []

    def solve(matrix, rhs, *, x0, rtol_override):
        calls.append(rtol_override)
        return np.zeros_like(rhs), "spsolve", 0.0

    monkeypatch.setattr(model, "_solve_spd", solve)
    model.solve_with_joule(rad_max_iter=8)
    assert calls[0] == 1e-4 and calls[-1] is None
