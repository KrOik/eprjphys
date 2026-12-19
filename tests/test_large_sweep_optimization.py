"""Regression checks for large board sweeps, independent of wall-clock timings."""

import json
from dataclasses import replace

import numpy as np
import pytest

from eprjphys.core import performance_mode as perf
from eprjphys.core.interface_profiles import GENERIC
from eprjphys.server import http_bridge as bridge
from eprjphys.server.result_pages import ResultPages
from eprjphys.solvers import board_studies, parallel_pool, pdn_ac
from eprjphys.solvers import gnd_return as gnd
from eprjphys.solvers.mesh_25d import BoardDiscretization
from test_channel_layout_reuse import lane
from test_field_studies import board_case, scan_config
from test_parallel_pool_and_sweeps import _pdn_fixture
from test_progressive_bridge_jobs import _request
from test_progressive_bridge_jobs import rail as live_rail
from test_progressive_bridge_jobs import server as live_server

server = live_server
rail = live_rail


def test_rail_cache_only_ignores_nonbinding_grid_limits(server, rail, monkeypatch):
    original = perf.compute_performance_budget()
    limit = 6_000_001
    monkeypatch.setattr(
        perf, "compute_performance_budget", lambda **kw: replace(original, max_grid_cells=limit)
    )
    req = dict(board_token=rail["board_token"], performance_mode=True, dx_mm=0.5)
    first = _request(server, "scan-rails", req)
    limit -= 1000
    cached = _request(server, "scan-rails", dict(req, progressive=True))
    assert cached["status"] == "done" and cached["cache_hit"]
    assert cached["rails"] == first["rails"]
    assert _request(server, "scan-rails", req)["cache_hit"]
    assert not _request(server, "scan-rails", dict(req, force_refresh=True)).get("cache_hit")
    board = board_case()
    assert bridge._dc_scan_grid_key(board, 0.01, 300_000) == 300_000
    assert bridge._dc_scan_grid_key(board, 0.01, 400_000) == 400_000


def test_via_model_receives_shared_grid_budget(server, rail, monkeypatch):
    limits = []
    original = bridge.CachedDCIRModel.from_board

    def check(*args, **kwargs):
        limits.append((kwargs["max_grid_cells"], kwargs["discretization"].max_grid_cells))
        return original(*args, **kwargs)

    monkeypatch.setattr(bridge.CachedDCIRModel, "from_board", staticmethod(check))
    _request(server, "study/dc-via/preview", dict(rail, performance_mode=True))
    assert len(limits) == 1 and limits[0][0] == limits[0][1] > 500_000


def test_cgroup_limits_include_parent_and_ignore_unlimited(tmp_path):
    path = tmp_path / "membership"
    leaf = tmp_path / "service" / "workers"
    leaf.mkdir(parents=True)
    path.write_text("4:devices:/other\n0::/service/workers\n")
    (leaf / "memory.max").write_text("max")
    assert perf._cgroup_memory_mb(path, tmp_path) is None
    (leaf.parent / "memory.max").write_text(str(1024 << 20))
    (leaf.parent / "memory.current").write_text(str(924 << 20))
    (leaf / "memory.max").write_text(str(512 << 20))
    (leaf / "memory.current").write_text(str(16 << 20))
    assert perf._cgroup_memory_mb(path, tmp_path) == (512, 100)
    (leaf / "memory.current").write_text(str(513 << 20))
    assert perf._cgroup_memory_mb(path, tmp_path) == (512, 0)


def test_sweep_reserves_current_headroom_once(monkeypatch):
    budget = replace(
        perf.compute_performance_budget(),
        cpu_threads=19,
        available_ram_mb=18000,
        memory_limit_mb=18000,
    )
    monkeypatch.setattr(parallel_pool, "current_performance_budget", lambda: budget)
    monkeypatch.setattr(parallel_pool, "_detect_system_memory_mb", lambda: (18000, 7100))
    executor = parallel_pool.ParallelSweepExecutor(
        worker_memory_mb=2000, shared_memory_mb=200, max_blas_threads=1
    )
    plan = executor.plan(10, 1_000_000)
    assert (plan.workers, plan.blas_threads) == (3, 1)
    uniform = parallel_pool.ParallelSweepExecutor(worker_memory_mb=1000, uniform_cost=True)
    assert uniform.plan(10, 1_000_000).workers == 5
    monkeypatch.setattr(parallel_pool, "_detect_system_memory_mb", lambda: (18000, 0))
    assert executor.plan(10, 1_000_000) == plan
    assert parallel_pool.ParallelSweepExecutor().plan(10, 1_000_000).workers == 1


def test_pdn_drops_only_overwritten_coarse_anchors(monkeypatch):
    args = list(_pdn_fixture(dx=0.5, count=5))
    # Extend only the far end of the ground plane, keeping the contact indices.
    grid, board = args[:2]
    board.polygons[1] = replace(
        board.polygons[1], exterior_mm=((0, 0), (20, 0), (20, 36), (0, 36), (0, 0))
    )
    board.outline = replace(board.outline, exterior_mm=board.polygons[1].exterior_mm)
    args[0] = BoardDiscretization(board, grid.dx_mm)
    args[7] = True
    expected, stats = pdn_ac._copper(*args)
    assert stats["coarse_anchors"] == 5
    seen = []
    solve = pdn_ac._solve_anchor

    def capture(model, freq):
        seen.append(freq)
        return solve(model, freq)

    monkeypatch.setattr(pdn_ac, "_solve_anchor", capture)
    actual, stats = pdn_ac._copper(*args, full_prefix=2)
    assert sorted(seen) == list(args[5][2:])
    assert stats["coarse_anchors"] == 3
    np.testing.assert_array_equal(actual, expected[2:])
    args[7] = False
    seen.clear()
    full, stats = pdn_ac._copper(*args, full_prefix=2)
    assert sorted(seen) == list(args[5])
    assert stats["coarse_anchors"] == 0 and len(full) == 5


def test_broad_multiport_auto_matches_parallel_direct(monkeypatch):
    budget = replace(perf.compute_performance_budget(), cpu_threads=2)
    monkeypatch.setattr(perf, "compute_performance_budget", lambda **kw: budget)
    cfg = replace(scan_config(), dx_mm=0.25, n_points=25, max_refinement_points=0)
    cfg.aggressors = [replace(cfg.aggressors[0], port_id=f"p{i}", x_mm=10.5 + i) for i in range(4)]
    board = board_case()
    with perf.performance_budget_scope(True):
        auto = gnd.solve_gnd_return_noise_scan(board, cfg)
        direct = gnd.solve_gnd_return_noise_scan(board, replace(cfg, sweep_solver="direct"))
    assert auto.summary["sweep_backend"] == "process"
    assert auto.summary["sweep_solver"] == "direct"
    assert auto.summary["krylov_rank"] == 0
    assert auto.summary["direct_fallback_hz"] == []
    assert auto.frequencies_hz == direct.frequencies_hz
    assert auto.coupling_matrix == direct.coupling_matrix


def test_full_spectra_use_lossless_bounded_pages():
    lanes = [lane(str(i), i % 2 == 0) for i in range(24)]
    profiles = [GENERIC] * len(lanes)
    config = dict(points=257, spectrum=True)
    expected = board_studies._solve_channels(lanes, profiles, config)
    with perf.performance_budget_scope(True):
        actual = board_studies._solve_channels(lanes, profiles, config)
    assert actual == expected
    cache = ResultPages()
    view = cache.channel("vault", "token", {"lanes": actual})
    assert len(view["lanes"]) == len(lanes)
    for index, original in enumerate(expected):
        result = cache.read("vault", "token", "channel", view["lane_page_id"], index)
        assert result == json.loads(json.dumps(original))
        assert "spectrum" not in view["lanes"][index]
    actual[0]["spectrum"]["h"][0][0] = float("nan")
    with pytest.raises(ValueError):
        cache.channel("vault", "token", {"lanes": actual})
