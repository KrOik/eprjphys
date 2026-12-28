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


def test_feedback_reuses_full_thermal_solution_between_electrical_steps(trial, monkeypatch):
    model = trial[3]
    solve = model.solve_with_joule
    starts = []

    def track(**kwargs):
        seed = kwargs["_initial_delta_t_full"]
        assert kwargs["_feedback_update"] == bool(starts)
        if starts:
            np.testing.assert_array_equal(seed, model._last_delta_t_flat)
        starts.append(seed)
        return solve(**kwargs)

    monkeypatch.setattr(model, "solve_with_joule", track)
    _, _, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert converged and len(starts) == iterations >= 2
    assert starts[0] is None and np.any(starts[1])


def test_exhausted_iteration_budget_keeps_matching_losses_and_heat(trial, monkeypatch):
    monkeypatch.setattr(thermal_feedback, "_MAX_ITERATIONS", 1)
    ir, result, iterations, converged = thermal_feedback.solve_feedback(*trial)
    assert iterations == 1 and not converged
    assert result.total_power_w == pytest.approx(0.5 + ir.joule_power_map_w.sum())


def test_feedback_respects_cancellation_and_rejects_non_finite(trial, monkeypatch):
    import threading

    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    cancel_evt = threading.Event()
    cancel_evt.set()
    tok = current_cancel.set(cancel_evt)
    try:
        with pytest.raises(SolverWorkerError):
            thermal_feedback.solve_feedback(*trial)
    finally:
        current_cancel.reset(tok)

    board, dc, grid, model, ambient = trial
    orig_solve = model.solve_with_joule

    def _nan_solve(*args, **kwargs):
        from dataclasses import replace

        res = orig_solve(*args, **kwargs)
        bad = res.temperature_c.copy()
        bad[0, 0, 0] = np.nan
        return replace(res, temperature_c=bad)

    monkeypatch.setattr(model, "solve_with_joule", _nan_solve)
    with pytest.raises(ValueError, match="温度场无效"):
        thermal_feedback.solve_feedback(board, dc, grid, model, ambient)


def test_feedback_rejects_non_finite_joule_and_stops_on_runaway(trial, monkeypatch):
    from dataclasses import replace

    board, dc, grid, model, ambient = trial

    # 1. Runaway ceiling stops early with converged=False instead of exhausting _MAX_ITERATIONS
    orig_solve = model.solve_with_joule

    def _runaway_solve(*args, **kwargs):
        res = orig_solve(*args, **kwargs)
        hot = np.full_like(res.temperature_c, 300.0)
        return replace(res, temperature_c=hot)

    monkeypatch.setattr(model, "solve_with_joule", _runaway_solve)
    _, _, iterations, converged = thermal_feedback.solve_feedback(board, dc, grid, model, ambient)
    assert iterations == 1
    assert converged is False

    # 2. Non-finite Joule power map raises ValueError before entering thermal solver
    monkeypatch.setattr(model, "solve_with_joule", orig_solve)
    orig_from_board = thermal_feedback.CachedDCIRModel.from_board

    def _bad_dc_from_board(*args, **kwargs):
        rail = orig_from_board(*args, **kwargs)
        orig_ir = rail.solve_with_temperature

        def _nan_ir(*a, **kw):
            ir_res = orig_ir(*a, **kw)
            bad_p = ir_res.joule_power_map_w.copy()
            bad_p[0, 0, 0] = np.nan
            return replace(ir_res, joule_power_map_w=bad_p)

        monkeypatch.setattr(rail, "solve_with_temperature", _nan_ir)
        return rail

    monkeypatch.setattr(thermal_feedback.CachedDCIRModel, "from_board", _bad_dc_from_board)
    with pytest.raises(ValueError, match="焦耳热功率场无效"):
        thermal_feedback.solve_feedback(board, dc, grid, model, ambient)
