"""Check the electrothermal fixed point on a synthetic board."""

import numpy as np
import pytest

from eprjphys.server import thermal_feedback
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import CachedThermalModel, HeatSourceSpec, ThermalLayerSpec
from test_thermal_2r_integration import _make_board_with_ic_footprints


@pytest.fixture
def trial():
    board = _make_board_with_ic_footprints()
    grid = BoardDiscretization(board, 1.0)
    dc = dict(net="VDD_3V3", source_refs=["U1"], sink_refs=["Q1"], total_current_a=4.0)
    model = CachedThermalModel.from_specs(
        layers=[ThermalLayerSpec(s.name, s.thickness_m) for s in board.copper_layers()],
        x_coords_mm=grid.x_coords_mm,
        y_coords_mm=grid.y_coords_mm,
        dx_mm=grid.dx_mm,
        dy_mm=grid.dx_mm,
        ambient_temp_c=35.0,
        heat_sources=[HeatSourceSpec("U1", "TopLayer", (8, 13, 12, 17), 0.5)],
    )
    return board, dc, grid, model, 35.0


def test_feedback_matches_dc_recomputed_at_local_temperature(trial):
    board, dc, grid, model, ambient = trial
    ir, result, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert converged and iterations >= 2
    assert model.compute_device_self_rth_c_per_w()["U1"] > 0
    cold = solve_dc_ir_from_board(board, **dc, discretization=grid, temp_c=ambient)
    hot = solve_dc_ir_from_board(board, **dc, discretization=grid, temp_c=result.temperature_c)
    assert ir.max_ir_drop_v > cold.max_ir_drop_v
    assert ir.joule_power_map_w.sum() > cold.joule_power_map_w.sum()
    assert ir.max_ir_drop_v == pytest.approx(hot.max_ir_drop_v, rel=1e-4)
    np.testing.assert_allclose(ir.joule_power_map_w, hot.joule_power_map_w, rtol=2e-4, atol=1e-10)
    assert result.total_power_w == pytest.approx(0.5 + ir.joule_power_map_w.sum())


def test_exhausted_iteration_budget_keeps_matching_losses_and_heat(trial, monkeypatch):
    monkeypatch.setattr(thermal_feedback, "_MAX_ITERATIONS", 1)
    ir, result, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert iterations == 1 and not converged
    assert result.total_power_w == pytest.approx(0.5 + ir.joule_power_map_w.sum())
