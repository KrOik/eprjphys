"""Independent stamps, sparse-solve oracles and a repeatable 100k-node benchmark."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from time import perf_counter
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.sparse import coo_matrix, csc_matrix, csr_matrix, diags, eye
from scipy.sparse.linalg import splu, spsolve

from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.solvers import dc_ir_core, field_operator, parallel_linalg
from eprjphys.solvers.field_operator import DirichletPattern, RebuildRequiredError
from eprjphys.solvers.parallel_linalg import ParallelSpdSolver, WoodburyUpdater, solve_multi_rhs


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


class _Legacy:
    """Original COO-to-CSR assembly with the same eliminated nodes and boundary RHS."""

    def __init__(self, u, v, free, fixed):
        i, j = free[u], free[v]
        self.both = (i >= 0) & (j >= 0)
        self.u, self.v = i[self.both], j[self.both]
        self.boundary = []
        for a, b, end in ((i, j, v), (j, i, u)):
            edge = (a >= 0) & (b < 0)
            self.boundary.append((edge, a[edge], fixed[end[edge]]))
        ids = np.arange((free >= 0).sum())
        self.row = np.r_[ids, self.u, self.v]
        self.col = np.r_[ids, self.v, self.u]

    def assemble(self, weights, loads):
        diag = np.zeros(len(loads), dtype=weights.dtype)
        rhs = loads.copy()
        g = weights[self.both]
        np.add.at(diag, self.u, g)
        np.add.at(diag, self.v, g)
        for edges, ids, voltage in self.boundary:
            np.add.at(diag, ids, weights[edges])
            np.add.at(rhs, ids, weights[edges] * voltage)
        data = np.concatenate((diag, -g, -g))
        return coo_matrix((data, (self.row, self.col)), shape=(len(rhs), len(rhs))).tocsr(), rhs


def _grid(rows, cols):
    """Rectangular sheet with grounded perimeter ghosts and one free DOF per cell."""
    grid = np.arange(rows * cols, dtype=np.int32).reshape(rows, cols)
    edge = np.r_[grid[0], grid[-1], grid[:, 0], grid[:, -1]]
    u = np.r_[grid[1:].ravel(), grid[:, 1:].ravel(), edge]
    v = np.r_[grid[:-1].ravel(), grid[:, :-1].ravel(), np.full_like(edge, grid.size)]
    return u, v, np.r_[grid.ravel(), -1], np.zeros(grid.size + 1)


@pytest.mark.parametrize("dtype", [np.float64, np.complex128])
def test_sorted_stamps_no_rebuild_and_no_alias_between_steps(dtype, monkeypatch):
    rng = np.random.default_rng(57)
    # Two directions, a parallel pair, self loops, unequal clamps and a floating row.
    u = np.r_[0, 1, 2, 1, 0, 1, 1, 2, rng.integers(0, 80, 2400)]
    v = np.r_[1, 0, 1, 2, 3, 2, 1, 2, rng.integers(0, 80, 2400)]
    free = np.full(81, -1, dtype=np.int32)
    free[np.arange(81) % 3 != 0] = rng.permutation(54)
    free[80], free[1] = free[1], free[80]
    fixed = rng.normal(size=81)
    old = _Legacy(u, v, free, fixed)
    new = DirichletPattern(u, v, free, fixed)
    monkeypatch.setattr(field_operator, "coo_matrix", lambda *a, **k: pytest.fail("rebuilt"))
    states = []
    for _ in range(4):
        weights = rng.normal(size=len(u)).astype(dtype)
        if np.issubdtype(dtype, np.complexfloating):
            weights += 1j * rng.normal(size=len(u))
        weights *= 2000.0  # representative copper kS; expose summation-order drift
        weights[::9] = 0
        loads = rng.normal(size=new.n).astype(dtype)
        expected, target = old.assemble(weights, loads)
        data, rhs = new.assemble_values(weights, loads)
        csc = csc_matrix((data, new.indices, new.indptr), shape=new.shape, copy=False)
        csr, result = new.assemble(weights, loads)
        assert csc.has_canonical_format and isinstance(csr, csr_matrix)
        assert np.shares_memory(csr.indices, new.indices)
        assert np.shares_memory(csr.indptr, new.indptr)
        assert np.max(np.abs(target - rhs)) < 1e-13
        assert np.array_equal(rhs, result) and not np.shares_memory(result, loads)
        for mat in (csc, csr):
            assert np.max(np.abs((mat - expected).data), initial=0) < 1e-13
        states.append((csr, csr.data.copy()))
    for mat, saved in states:
        np.testing.assert_array_equal(mat.data, saved)


def test_empty_and_zero_weight_stamps():
    u = np.array([0, 1])
    v = np.array([1, 0])
    for free in (np.array([-1, -1]), np.array([0, -1]), np.array([0, 1])):
        pattern = DirichletPattern(u, v, free, np.ones(2))
        a, b = pattern.assemble(np.zeros(2), np.zeros(pattern.n))
        assert a.shape == (pattern.n, pattern.n)
        assert not np.any(a.data) and not np.any(b)
        np.testing.assert_array_equal(a.indptr, pattern.indptr)


def _sheet(rows=32, cols=64):
    grid = _grid(rows, cols)
    p = DirichletPattern(*grid)
    rng = np.random.default_rng(42)
    g = 1.0 + 0.08 * rng.random(len(grid[0]))
    b = np.zeros(p.n)
    b[(rows // 2) * cols + cols // 2] = 1.0
    return p, g, b


def _drift(p, g, b, steps=4):
    # A nonuniform, smooth temperature field; constant load current.
    temp = 1.0 + 0.25 * np.sin(np.linspace(0, 7.0, len(g)))
    for i in range(steps):
        yield p.assemble(g / (1 + 0.00393 * i * temp), b)[0]


def test_dc_cache_real_amg_temperature_drift_and_explicit_warm_start():
    pytest.importorskip("pyamg")
    p, g, b = _sheet()
    hot = dc_ir_core._CachedSpdFactorSolver()
    cold_counts, hot_counts = [], []
    for a in _drift(p, g, b):
        solution, method, err = hot.solve(a, b, solver="pyamg")
        assert method == "pyamg" and err < 1e-11
        oracle = spsolve(a, b)
        assert np.max(abs(solution - oracle)) < 1e-11
        hot_counts.append(hot.last_iterations)
        cold = ParallelSpdSolver("pyamg")
        cold.solve(a, b)
        cold_counts.append(cold.last_iterations)
        # A caller modifying the returned solution must not corrupt the next guess.
        solution[:] = np.nan
    assert (hot.amg_builds, hot.amg_reuses, hot.lu_builds) == (1, 3, 0)
    assert sum(hot_counts[1:]) < sum(cold_counts[1:])
    x, method, err = hot.solve(a, -b, solver="pyamg", x0=-oracle)
    assert method == "pyamg" and hot.last_iterations == 0 and err < 1e-11
    assert np.max(abs(x + oracle)) < 1e-11


def test_stale_amg_rebuilt_only_on_degradation_and_different_graph():
    pytest.importorskip("pyamg")
    n = 144
    cache = ParallelSpdSolver("pyamg")
    a = eye(n, format="csr")
    b = np.ones(n)
    cache.solve(a, b)
    # Reusing the identity inverse on this ill-scaled diagonal takes >16 steps.
    # Mutate the SAME matrix to catch accidental numerical aliasing in level 0.
    a.data[:] = np.geomspace(1.0, 1e4, n)
    x, method, err = cache.solve(a, b)
    assert method == "pyamg" and err < 1e-11
    assert np.max(abs(x - 1 / a.data)) < 1e-11
    assert (cache.amg_builds, cache.amg_rebuilds, cache.lu_builds) == (2, 1, 0)
    # Same dimension and nnz but a different stencil: do not attempt stale PCG.
    for offset in (1, 2):
        c = eye(n, format="csr") + csr_matrix(
            ([0.1, 0.1], ([0, offset], [offset, 0])), shape=(n, n)
        )
        _, method, err = cache.solve(c, b)
        assert method == "pyamg" and err < 1e-11
    assert (cache.amg_builds, cache.amg_rebuilds) == (4, 1)


def test_optional_native_priority_checked_residual_and_cold_fallback(monkeypatch):
    a = diags([2.0, 3.0, 4.0], format="csr")
    b = np.arange(1.0, 4.0)
    expected = b / a.diagonal()
    calls = []

    def native(matrix, rhs):
        calls.append(matrix.shape)
        return spsolve(matrix, rhs)

    module = SimpleNamespace(spsolve=native)
    monkeypatch.setitem(sys.modules, "pypardiso", module)
    with performance_budget_scope(False):
        assert ParallelSpdSolver().solve(a, b)[1] == "spsolve"
        assert not calls
    with performance_budget_scope(True):
        cache = ParallelSpdSolver()
        x, name, _ = cache.solve(a, b)
        assert name == "pardiso" and calls == [a.shape]
        np.testing.assert_allclose(x, expected)
        np.testing.assert_allclose(cache.solve_multi_rhs(a, b[:, None]), expected[:, None])
        assert cache.last_method == "pardiso" and cache.amg_builds == 0
        loads = np.tile(b[:, None], (1, 5))
        solved = solve_multi_rhs(a, loads, cache=cache, block_size=2)
        assert len(calls) == 5  # two prior calls, then 2 + 2 + 1
        assert np.max(abs(a @ solved - loads)) < 1e-11
        # Loaded DLL, but wrong answer: reject by residual even without an exception.
        module.spsolve = lambda mat, rhs: np.zeros_like(rhs)
        if "pyamg" not in sys.modules:
            pytest.importorskip("pyamg")
        x, name, _ = cache.solve(a, b)
        assert name == "pyamg"
        np.testing.assert_allclose(x, expected)


def test_last_block_nan_is_rejected_even_when_first_block_is_accurate(monkeypatch):
    a = eye(12, format="csr")
    loads = np.column_stack([np.ones(12), np.full(12, 2.0)])

    def native(matrix, block):
        return block if block[0, 0] == 1 else np.full_like(block, np.nan)

    monkeypatch.setattr(parallel_linalg, "rhs_block_size", lambda n: 1)
    monkeypatch.setitem(sys.modules, "pypardiso", SimpleNamespace(spsolve=native))
    monkeypatch.setitem(sys.modules, "pyamg", None)
    with performance_budget_scope(True):
        cache = ParallelSpdSolver()
        np.testing.assert_array_equal(cache.solve_multi_rhs(a, loads), loads)
        assert cache.last_method == "spsolve"


def test_missing_optional_dependencies_keep_one_fallback_lu(monkeypatch):
    def broken(*args):
        raise OSError("native runtime missing")

    a = diags([2.0, 4.0], format="csr")
    b = np.array([[3.0, 2.0], [1.0, 2.0]])
    monkeypatch.setitem(sys.modules, "pypardiso", SimpleNamespace(spsolve=broken))
    monkeypatch.setitem(sys.modules, "pyamg", None)
    with performance_budget_scope(True):
        cache = ParallelSpdSolver()
        for i in (1, 2, 3):
            x = cache.solve_multi_rhs(a, b * i, immutable_operator=True)
            assert cache.last_method == "spsolve"
            np.testing.assert_allclose(a @ x, b * i)
            monkeypatch.setitem(sys.modules, "pypardiso", None)
        assert cache.lu_builds == 1 and cache.amg_builds == 0


def test_lu_reuse_after_small_drift_and_numeric_mutation():
    p, g, b = _sheet()
    cache = ParallelSpdSolver("spsolve")
    for a in _drift(p, g, b):
        x, method, err = cache.solve(a, b)
        assert method == "spsolve" and err < 1e-11
        assert np.max(np.abs(x - spsolve(a, b))) < 1e-11
    assert 0 < cache.last_iterations <= 10 and cache.lu_builds == 1
    # Even when an immutable contract was broken a stale result cannot be returned.
    a = eye(30, format="csr")
    b = np.ones((30, 3))
    cache.solve_multi_rhs(a, b, immutable_operator=True)
    a.data *= 2
    np.testing.assert_allclose(cache.solve_multi_rhs(a, b, immutable_operator=True), b / 2)


def test_block_triangular_and_threaded_pcg_vs_column_oracle(monkeypatch):
    p, g, b = _sheet(20, 32)
    a, _ = p.assemble(g, b)
    rng = np.random.default_rng(991)
    loads = rng.normal(size=(p.n, 7))
    loads[:, 1] = 0
    loads[:, -1] = loads[:, 0]
    lu = splu(a.tocsc())
    expected = np.column_stack([lu.solve(col) for col in loads.T])
    blocks = []

    def triangular(block):
        assert block.flags.f_contiguous
        blocks.append(block.shape[1])
        return lu.solve(block)

    factor = SimpleNamespace(shape=lu.shape, solve=triangular)
    solved = solve_multi_rhs(None, loads, factor=factor, block_size=3)
    assert blocks == [3, 3, 1]
    assert np.max(np.abs(solved - expected)) < 1e-11
    assert np.max(abs(solve_multi_rhs(a, loads, solver="splu") - expected)) < 1e-11
    pytest.importorskip("pyamg")
    cache = ParallelSpdSolver("pyamg", rtol=1e-13)
    with performance_budget_scope(True) as budget:
        for nworkers in (1, 2, 3):
            config = replace(budget, cpu_threads=nworkers)
            monkeypatch.setattr(parallel_linalg, "current_performance_budget", lambda c=config: c)
            actual = solve_multi_rhs(a, loads, cache=cache, block_size=3)
            assert cache.last_method == "pyamg" and cache.last_workers == nworkers
            assert np.max(abs(actual - expected)) < 1e-11
        config = replace(budget, cpu_threads=16, available_ram_mb=256)
        monkeypatch.setattr(parallel_linalg, "current_performance_budget", lambda: config)
        assert parallel_linalg._workers(1_000_000, 16) == 1
    assert (cache.amg_builds, cache.amg_reuses, cache.lu_builds) == (1, 2, 0)


def test_complex_factored_port_solve_preserves_imaginary_parts_with_real_loads():
    a = diags([2 + 1j, 0.8 - 0.3j, 1 - 1j], format="csc")
    loads = np.arange(15.0).reshape(3, 5)
    out = solve_multi_rhs(None, loads, factor=splu(a), block_size=2)
    assert np.iscomplexobj(out)
    assert np.max(np.abs(a @ out - loads)) < 1e-11


def test_woodbury_via_addition_removal_and_nonzero_clamp(monkeypatch):
    p, g, b = _sheet(24, 32)
    a, _ = p.assemble(g, b)
    lu = splu(a.tocsc())
    base = lu.solve(b)

    def forbidden(*args):
        pytest.fail("refactored the full grid")

    monkeypatch.setattr(parallel_linalg, "splu", forbidden)
    updater = WoodburyUpdater(a, factor=lu)
    # Dense reference stamps, including the eliminated node's RHS correction.
    u = np.array([4, 83, 83, 47, -1, 6])
    v = np.array([331, 84, 84, -1, 19, 6])
    delta = np.array([3.0, -g[0] * 0.85, 0.02, 2.0, 0.3, -1.0])
    drop = np.array([0.0, 0.0, 0.0, -1.8, 3.3, 0.0])
    edited, rhs = a.tolil(), b.copy()
    for i, j, dg, phi in zip(u, v, delta, drop, strict=True):
        if i >= 0:
            edited[i, i] += dg
            rhs[i] -= dg * phi
        if j >= 0:
            edited[j, j] += dg
            rhs[j] += dg * phi
        if min(i, j) >= 0:
            edited[i, j] -= dg
            edited[j, i] -= dg
    expected = spsolve(edited.tocsc(), rhs)
    result = updater.solve_edges(b, u, v, delta, fixed_drop=drop, base_solution=base)
    assert np.max(abs(result - expected)) < 1e-10
    assert np.max(abs(updater.solve_edges(b, [], [], []) - base)) < 1e-12
    with pytest.raises(ValueError):
        updater.solve_edges(b, [p.n], [0], [1])


def test_woodbury_dense_coupling_multi_rhs_and_floating_component():
    p, g, b = _sheet(6, 7)
    a, _ = p.assemble(g, b)
    rng = np.random.default_rng(33)
    u, v = rng.normal(size=(2, p.n, 3))
    c = np.array([[0.08, 0.04, 0.0], [-0.02, 0.03, 0.0], [0.0, 0.0, 0.0]])
    loads = np.column_stack([b, np.ones_like(b)])
    target = np.linalg.solve(a.toarray() + u @ c @ v.T, loads)
    x = WoodburyUpdater(a).solve(loads, u, c, v)
    assert np.max(abs(target - x)) < 1e-10
    with pytest.raises(RebuildRequiredError):
        WoodburyUpdater(eye(3, format="csr")).solve_edges(np.ones(3), [0], [-1], [-1.0])


def test_request_spans_count_repeated_solves_and_report_failed_corrections():
    from eprjphys.core.observability import (
        TimingCollector,
        activate_timing_collector,
        reset_timing_collector,
    )

    a = eye(16, format="csr")
    b = np.ones(16)
    cache = dc_ir_core._CachedSpdFactorSolver()
    tracker = TimingCollector("id", "solve")
    token = activate_timing_collector(tracker)
    try:
        cache.solve(a, b)
        cache.solve(a, b * 2)
        with pytest.raises(RebuildRequiredError):
            WoodburyUpdater(a).solve_edges(b, [1], [-1], [-1])
        spans = tracker.seal()["operations"]
        assert spans["solver.parallel_spd"]["completed"] == 2
        assert spans["solver.woodbury_update"]["failed"] == 1
    finally:
        reset_timing_collector(token)


def test_zero_pii_bucketed_stages_and_opt_out(tmp_path, monkeypatch):
    from eprjphys.core.telemetry import TELEMETRY_SPOOL_FILENAME, get_telemetry_tracker

    for key in ("DO_NOT_TRACK", "EPRJPHYS_TELEMETRY", "EPRJPHYS_TELEMETRY_ENDPOINT"):
        monkeypatch.delenv(key, raising=False)
    get_telemetry_tracker().set_privacy(enabled=True)

    def exercise():
        cache = ParallelSpdSolver("spsolve")
        a = eye(60, format="csr")
        b = np.ones(60)
        cache.solve(a, b)
        cache.solve(a, b)
        cache.solve_multi_rhs(a, b[:, None])
        WoodburyUpdater(a).solve_edges(b, [0], [1], [1])

    exercise()
    spool = get_telemetry_tracker().telemetry_dir / TELEMETRY_SPOOL_FILENAME
    raw = spool.read_text(encoding="utf-8")
    assert str(tmp_path) not in raw
    for event in ("solver.parallel_spd", "solver.parallel_rhs", "solver.woodbury_update"):
        assert raw.count(event) == 1
    for line in raw.splitlines():
        assert set(json.loads(line)["properties"]) == {"nodes_bucket", "columns_bucket"}
    for key, value in (("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")):
        monkeypatch.setenv(key, value)
        reset_default_tracker()
        exercise()
        assert spool.read_text(encoding="utf-8") == raw
        monkeypatch.delenv(key)


def test_real_sheet_electrothermal_drift_and_joint_roi_cache(monkeypatch):
    pytest.importorskip("pyamg")
    from shapely.geometry import box

    from eprjphys.solvers import CachedDCIRModel, CoupledRoiConfig, LayerCopperSpec, TerminalSpec

    monkeypatch.setitem(sys.modules, "pypardiso", None)

    def sheet(size):
        return CachedDCIRModel.from_specs(
            [LayerCopperSpec("L", 35e-6, polygons=[box(0, 0, size, size)])],
            [TerminalSpec("S", "L", box(0.1, 0.1, 0.9, size - 0.1), voltage_v=3.3)],
            [TerminalSpec("D", "L", box(size - 0.9, 0.1, size - 0.1, size - 0.1), current_a=1.0)],
            dx_mm=1,
            dy_mm=1,
            bounds_mm=(0.0, 0.0, size, size),
        )

    # Physical DC conductance is updated by CachedDCIRModel, not the test.
    model = sheet(65)
    phase = np.arange(model.copper_mask.size).reshape(model.copper_mask.shape) / 100
    for i in range(3):
        temp = 20.0 + i * (1.0 + 0.25 * np.sin(phase))
        with performance_budget_scope(True):
            got = model.solve_with_temperature(temp)
        expected = sheet(65).solve_with_temperature(temp, solver="spsolve")
        assert got.solver_used == "pyamg" and got.balance.passed
        assert np.max(abs(got.node_voltage_v - expected.node_voltage_v)) < 1e-10
    assert (model._spd_solver.amg_builds, model._spd_solver.amg_reuses) == (1, 2)

    # A trace system with >4000 DOFs: concurrent interface columns, but
    # indefinite subdomain saddle systems must stay on pivoted direct factors.
    model = sheet(38)
    cfg = CoupledRoiConfig(rois=((15, 14, 19, 17),), factor=2)
    for temp in (25.0, 26.0):
        with performance_budget_scope(False):
            ref = sheet(38).solve_with_temperature(temp, coupled_roi=cfg)
        with performance_budget_scope(True):
            got = model.solve_with_temperature(temp, coupled_roi=cfg)
        assert (ref.solver_used, got.solver_used) == ("schur_lu", "schur_pyamg")
        assert got.balance.passed and got.roi_refinement.interface_residual_a < 1e-10
        assert np.max(abs(got.node_voltage_v - ref.node_voltage_v)) < 1e-11
        assert abs(got.joule_power_w - ref.joule_power_w) < 1e-11
    cache = model._adaptive_dc._coarse_solver
    assert cache.amg_builds == 1 and cache.amg_reuses >= 3 and cache.lu_builds == 0


def test_actual_multiport_streaming_reuses_one_amg_across_blocks(monkeypatch):
    pytest.importorskip("pyamg")
    from eprjphys.core.dc_precheck import envelope_spec, resolve_precheck
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, Pad, StackupLayer
    from eprjphys.solvers import current_sensitivity

    monkeypatch.setitem(sys.modules, "pypardiso", None)
    refs = ("L1", "L2", "L3", "L4", "L5")
    pads = [Pad("S", "1", "P", "Top", 0.5, 32, 1, 64)]
    pads.extend(Pad(name, "1", "P", "Top", 63.5, 5.5 + 12 * i, 1, 1) for i, name in enumerate(refs))
    plane = ((0, 0), (64, 0), (64, 64), (0, 64), (0, 0))
    board = BoardGeometry(
        "test",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        pads=pads,
        polygons=[CopperPolygon("P", "Top", plane)],
    )
    plan = resolve_precheck(
        None,
        voltage_v=3.3,
        current_a=1.0,
        sink_currents=None,
        sink_weights=None,
        temp_c=25,
        source_refs=("S",),
        sink_refs=refs,
    )
    spec = envelope_spec(board, None, plan, net="P", source_refs=("S",), sink_refs=refs)
    with performance_budget_scope(False):
        base = current_sensitivity.unit_response(board, spec, "P", 1.0)
    blocks = []

    def observe(mat, rhs, **kwargs):
        out = solve_multi_rhs(mat, rhs, **kwargs)
        owner = kwargs["cache"]
        blocks.append((rhs.shape[1], owner.last_method, owner.amg_builds, owner.amg_reuses))
        return out

    monkeypatch.setattr(current_sensitivity, "rhs_block_size", lambda n: 2)
    monkeypatch.setattr(current_sensitivity, "solve_multi_rhs", observe)
    with performance_budget_scope(True):
        new = current_sensitivity.unit_response(board, spec, "P", 1.0)
    assert blocks == [(2, "pyamg", 1, 0), (2, "pyamg", 1, 1), (1, "pyamg", 1, 2)]
    assert new.diagnostics["max_kcl_residual_a"] < 1e-10
    assert new.diagnostics["reciprocity_error_mohm"] < 1e-10
    assert np.max(abs(new.transfer_mohm - base.transfer_mohm)) < 1e-11
    assert np.max(abs(new.copper - base.copper)) < 1e-11


def test_reject_invalid_systems_and_near_floating_edits():
    a = eye(3, format="csr")
    b = np.ones(3)
    cache = ParallelSpdSolver()
    for bad in (b[:2], b[:, None], b * np.nan, b * 1j):
        with pytest.raises(ValueError):
            cache.solve(a, bad)
    with pytest.raises(ValueError):
        cache.solve_multi_rhs(a, b[:, None], block_size=0)
    updater = WoodburyUpdater(a)
    for weight in ([np.inf], [1.0j], [1.0, 2.0]):
        with pytest.raises(ValueError):
            updater.solve_edges(b, [1], [0], weight)
    with pytest.raises(RebuildRequiredError):
        updater.solve_edges(b, [1], [-1], [-1 + 1e-15])


def _paired(label, baseline, candidate, *, repeat=3):
    """Alternate execution order, never assert a noisy wall-clock threshold."""
    costs = [[], []]
    results = [None, None]
    for trial in range(repeat):
        for i in (trial % 2, 1 - trial % 2):
            start = perf_counter()
            out = (baseline, candidate)[i]()
            costs[i].append(1000 * (perf_counter() - start))
            results[i] = out
    before, after = map(np.median, costs)
    print(f"{label}: {before:.3f} -> {after:.3f} ms ({before / after:.3f}x, median of {repeat})")
    return results


def test_large_grid_assembly_backsolve_and_woodbury():
    """320² unknowns, 205440 conductances. Use pytest -s -k large_grid for timings."""
    grid = _grid(320, 320)
    old = _Legacy(*grid)
    pattern = DirichletPattern(*grid)
    rng = np.random.default_rng(9)
    g = 1.0 + 0.08 * rng.random(len(grid[0]))
    b = np.zeros(pattern.n)
    b[160 * 320 + 160] = 1
    old.assemble(g, b)
    pattern.assemble(g, b)
    (reference, rb), (a, ab) = _paired(
        "102400 nodes, COO->CSR vs fixed CSC stamp (after setup)",
        lambda: old.assemble(g, b),
        lambda: pattern.assemble(g, b),
        repeat=9,
    )
    stamp_error = max(np.max(abs((reference - a).data), initial=0), np.max(abs(rb - ab)))
    assert stamp_error < 1e-13
    start = perf_counter()
    lu = splu(a.tocsc())
    base = lu.solve(b)
    print(f"Unchanged base factor + solve once: {(perf_counter() - start) * 1000:.3f} ms")
    loads = np.asfortranarray(np.column_stack([np.roll(b, j * 2017) for j in range(8)]))
    columns, block = _paired(
        "8 RHS, individual vs blocked backsolve (same LU)",
        lambda: np.column_stack([lu.solve(load) for load in loads.T]),
        lambda: solve_multi_rhs(None, loads, factor=lu),
    )
    rhs_error = np.max(abs(block - columns))
    assert rhs_error < 1e-11
    # Independent full restamp includes an added link, a removed edge, and
    # a local conductance perturbation. The new matrix is preassembled for LU.
    u, v = grid[:2]
    ids = np.array([16655, 41060, 71445])
    i, j = int(160 * 320 + 160), int(161 * 320 + 162)
    delta = np.r_[-g[ids[0]], 0.05, -0.02, 1.8]
    changed = g.copy()
    changed[ids] += delta[:3]
    edited = _Legacy(np.r_[u, i], np.r_[v, j], *grid[2:]).assemble(np.r_[changed, 1.8], b)[0]
    updater = WoodburyUpdater(a, factor=lu)
    expected, actual = _paired(
        "4 edits, full refactor vs Woodbury (base factor and solution supplied)",
        lambda: splu(edited.tocsc()).solve(b),
        lambda: updater.solve_edges(
            b, np.r_[u[ids], i], np.r_[v[ids], j], delta, base_solution=base
        ),
    )
    woodbury_error = np.max(abs(actual - expected))
    assert woodbury_error < 1e-10
    print(
        f"Max absolute errors: assembly={stamp_error:.3e}, 8 RHS={rhs_error:.3e}, "
        f"Woodbury={woodbury_error:.3e}"
    )


def test_large_grid_amg_temperature_and_parallel_pcg():
    pytest.importorskip("pyamg")
    p, g, b = _sheet(320, 320)
    systems = list(_drift(p, g, b))
    hot = ParallelSpdSolver("pyamg", track_stage=False)
    hot.solve(systems[0], b)
    assert hot.last_method == "pyamg"
    print(f"102400 nodes, initial AMG PCG iterations: {hot.last_iterations}")
    cold_times, hot_times, cold_steps, hot_steps = [], [], [], []
    worst_error = worst_residual = 0.0
    for i, a in enumerate(systems[1:]):
        cold = ParallelSpdSolver("pyamg", track_stage=False)
        answers = []
        for cache in (cold, hot) if i % 2 == 0 else (hot, cold):
            start = perf_counter()
            x, method, error = cache.solve(a, b)
            (hot_times if cache is hot else cold_times).append(1000 * (perf_counter() - start))
            (hot_steps if cache is hot else cold_steps).append(cache.last_iterations)
            answers.append(x)
            worst_residual = max(worst_residual, error)
            assert method == "pyamg" and error < 1e-11
        worst_error = max(worst_error, np.max(abs(answers[0] - answers[1])))
    assert worst_error < 1e-10
    assert hot.amg_builds == 1 and hot.amg_reuses == 3 and hot.amg_rebuilds == 0
    assert sum(hot_steps) < sum(cold_steps)
    before, after = np.median(cold_times), np.median(hot_times)
    print(
        f"3 drift steps, cold AMG vs cached AMG + warm start: "
        f"{before:.3f} -> {after:.3f} ms ({before / after:.3f}x median); "
        f"iterations={cold_steps} -> {hot_steps}, max difference={worst_error:.3e}, "
        f"max true relative residual={worst_residual:.3e}"
    )
    loads = np.asfortranarray(np.column_stack([np.roll(b, 64 * i + 1) for i in range(4)]))

    def solve(enabled):
        with performance_budget_scope(enabled):
            out = hot.solve_multi_rhs(a, loads)
            assert hot.last_method == "pyamg" and hot.last_residual < 1e-11
            return out, hot.last_workers

    (serial, _), (parallel, workers) = _paired(
        "4 RHS, serial vs budgeted PCG (same V-cycle)", lambda: solve(False), lambda: solve(True)
    )
    diff = np.max(abs(parallel - serial))
    assert diff < 1e-11
    print(f"PCG workers={workers}, max difference={diff:.3e}")


def test_builtin_pcg_anisotropic_3d_pcb_without_optional_packages(monkeypatch):
    """Verify zero-dependency PCG on an anisotropic 3D PCB-like SPD system (>4,000 DOFs)."""
    monkeypatch.setitem(sys.modules, "pyamg", None)
    monkeypatch.setitem(sys.modules, "pypardiso", None)

    nl, ny, nx = 8, 24, 28  # 5,376 DOFs (> 4,000 threshold)
    n = nl * ny * nx
    idx = np.arange(n, dtype=np.int32).reshape(nl, ny, nx)
    rng = np.random.default_rng(2026)

    # Discontinuous copper islands/planes (400x lateral conductivity jump over FR4)
    copper = np.zeros((nl, ny, nx), dtype=bool)
    copper[1::2, 2:-2, 2:-2] = True  # solid inner reference planes with antipad cutouts
    copper[1::2, 8:11, 10:14] = False
    copper[0, 4:18, 5:22] = True  # outer power pour
    copper[-1, 6:20, 4:16] = True

    k_xy = np.where(copper, 1.35e-2, 3.0e-5) * (0.9 + 0.2 * rng.random((nl, ny, nx)))
    gx = 2.0 * k_xy[:, :, :-1] * k_xy[:, :, 1:] / (k_xy[:, :, :-1] + k_xy[:, :, 1:])
    gy = 2.0 * k_xy[:, :-1, :] * k_xy[:, 1:, :] / (k_xy[:, :-1, :] + k_xy[:, 1:, :])
    # Vertical Z coupling is ~300-800x stiffer than FR4 XY (thin prepreg dz << dx)
    z_scale = np.array([0.85, 0.35, 0.90, 0.30, 0.90, 0.35, 0.85])[:, None, None]
    gz = z_scale * (0.95 + 0.1 * rng.random((nl - 1, ny, nx)))

    diag = np.zeros((nl, ny, nx), dtype=np.float64)
    diag[:, :, :-1] += gx
    diag[:, :, 1:] += gx
    diag[:, :-1, :] += gy
    diag[:, 1:, :] += gy
    diag[:-1, :, :] += gz
    diag[1:, :, :] += gz
    # Top and bottom convection Robin boundary loss
    diag[0] += 3.5e-6
    diag[-1] += 2.5e-6

    rows = [idx.ravel()]
    cols = [idx.ravel()]
    vals = [diag.ravel()]
    for u_arr, v_arr, g_arr in (
        (idx[:, :, :-1], idx[:, :, 1:], gx),
        (idx[:, :-1, :], idx[:, 1:, :], gy),
        (idx[:-1, :, :], idx[1:, :, :], gz),
    ):
        u_f, v_f, w_f = u_arr.ravel(), v_arr.ravel(), -g_arr.ravel()
        rows.extend([u_f, v_f])
        cols.extend([v_f, u_f])
        vals.extend([w_f, w_f])

    mat = coo_matrix(
        (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
        shape=(n, n),
    ).tocsr()

    rhs = np.zeros((nl, ny, nx), dtype=np.float64)
    rhs[0, 9:13, 11:15] = 0.125  # localized IC heat source on Top Layer
    rhs[-1, 14:16, 8:10] = 0.04
    rhs_vec = rhs.ravel()

    cache = ParallelSpdSolver("auto", rtol=1e-10)
    sol, method, err = cache.solve(mat, rhs_vec)
    true_rel = np.linalg.norm(mat @ sol - rhs_vec) / np.linalg.norm(rhs_vec)
    oracle = spsolve(mat, rhs_vec)

    assert method == "pcg"
    assert cache.pcg_builds == 1 and cache.lu_builds == 0
    assert 0 < cache.last_iterations <= 60
    assert err < 1e-9 and true_rel < 1e-9
    np.testing.assert_allclose(sol, oracle, rtol=1e-8, atol=1e-8)

    # Radiation-like diagonal drift on the same CSR pattern reuses the cached hierarchy
    drifted = mat.copy()
    rad_bump = np.zeros((nl, ny, nx), dtype=np.float64)
    rad_bump[0] = 1.2e-6
    rad_bump[-1] = 0.9e-6
    drifted = (drifted + diags(rad_bump.ravel(), format="csr")).tocsr()
    sol2, method2, err2 = cache.solve(drifted, rhs_vec)
    true_rel2 = np.linalg.norm(drifted @ sol2 - rhs_vec) / np.linalg.norm(rhs_vec)
    assert method2 == "pcg"
    assert cache.pcg_builds == 1 and cache.pcg_reuses == 1 and cache.lu_builds == 0
    assert err2 < 1e-9 and true_rel2 < 1e-9

    # Multi-RHS on base operator also uses builtin PCG cleanly
    loads = np.column_stack([rhs_vec, np.roll(rhs_vec, 17)])
    multi = cache.solve_multi_rhs(mat, loads)
    assert cache.last_method == "pcg"
    assert np.linalg.norm(mat @ multi[:, 0] - loads[:, 0]) / np.linalg.norm(loads[:, 0]) < 1e-9

