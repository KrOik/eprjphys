"""Numerical and work-count guards for GND sweep reuse."""

from collections import namedtuple
from types import SimpleNamespace

import numpy as np
import pytest
from scipy.sparse import bmat
from shapely.geometry import box

from eprjphys.solvers import return_geometry as geometry
from eprjphys.solvers.gnd_return import _ViaTransfer
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern


def test_exhausted_projection_releases_inactive_factors(monkeypatch):
    # A capacitive island needs multiple expansion points. Force misses
    # without tying the test to a particular solver's roundoff.
    pattern = ReturnPattern(
        4,
        np.array([0, 2, 1]),
        np.array([1, 3, 2]),
        np.array([True, False, False, False]),
        2,
        [True],
    )
    sweep = KrylovSweep(pattern)
    monkeypatch.setattr(sweep, "_extend", lambda _: False)
    rhs = np.array([[0], [1], [0], [-1]], complex)
    for f in range(1, 9):
        weights = np.array([1, 2, 1j * f])
        matrix = pattern.assemble(weights)
        voltage, _, residual = sweep.solve(matrix, rhs, weights, f)
        assert residual < 1e-9
        assert np.all(np.isfinite(voltage))
        if f == 3:
            assert len(sweep._shifts) == 3
    assert sweep.direct_only and not sweep._shifts
    assert sweep.basis is None and sweep.seed is not None


def test_direct_batches_preserve_dc_order_and_short_refinements(monkeypatch):
    from eprjphys.solvers import gnd_return as gnd

    seen = []
    monkeypatch.setattr(gnd, "_frequency_point", lambda state, f, sweep: f * 2)
    for batch in ([0, 1, 2, 3, 4], [1.3, 1.6]):
        points = gnd._ordered_sweep(None, batch, None, seen.append, direct_threads=3)
        assert list(points) == [(f, f * 2) for f in batch]
    assert seen == [0, 1, 2, 3, 4, 1.3, 1.6]


def test_one_geometry_scan_per_sweep_and_no_rescan_of_supplied_report(monkeypatch):
    from eprjphys.solvers import gnd_return as gnd
    from test_field_studies import board_case, scan_config

    board = board_case()
    reports = []
    probes = []

    def inspect_routes(board, nets):
        reports.append(SimpleNamespace(crossings=[]))
        return reports[-1]

    def probe(board, selected, freq, **kwargs):
        probes.append(selected)
        return [{"status": "unavailable"} for _ in selected]

    monkeypatch.setattr(gnd, "scan_return_geometry", inspect_routes)
    monkeypatch.setattr(gnd, "evaluate_crossings", probe)
    gnd.solve_gnd_return_noise_scan(board, scan_config())
    assert len(reports) == 1
    crossings = [
        SimpleNamespace(net=f"CLK{i}", kind=SimpleNamespace(value="split"), layer="Top")
        for i in range(14)
    ]
    cached = SimpleNamespace(crossings=crossings)
    gnd.solve_gnd_return_noise_scan(board, scan_config(), return_geometry=cached)
    assert len(reports) == 1
    assert probes == [[], crossings[:12]]


@pytest.mark.parametrize("grounded", [True, False])
def test_floating_projection_reuses_graph_and_matches_block_assembly(grounded):
    u = np.array([1, 3, 5, 7, 0, 0, 1, 2, 3, 4, 4])
    v = np.array([2, 4, 6, 8, 1, 1, 3, 4, 5, 6, 3])
    pattern = ReturnPattern(9, u, v, (np.arange(9) == 0) & grounded, 4, [True] * 7)
    inc = pattern.incidence
    modes = inc @ pattern.modes
    prev = None
    for frequency in (1e-9, 1e4, 3e8):
        y = np.r_[np.full(4, 2e3 - 4j), (0.02 + 1j) * frequency * np.arange(1, 8) * 1e-12]
        full = pattern.assemble(y)
        weighted = modes.multiply(y[pattern.live, None])
        mixed = inc[:, pattern.local].T.tocsr() @ weighted
        block = full[pattern.local, :][:, pattern.local]
        expected = bmat([[block, mixed], [mixed.T, modes.T @ weighted]], format="csc")
        projected = pattern.project(full, y)
        np.testing.assert_array_equal(projected.toarray(), expected.toarray())
        if prev is not None:
            assert np.shares_memory(prev.indices, projected.indices)
            assert np.shares_memory(prev.indptr, projected.indptr)
            assert not np.shares_memory(prev.data, projected.data)
        prev = projected


def test_via_transfer_reversed_planes_and_stub_fallback():
    active = np.ones((3, 6, 6), bool)
    active[1] = False
    segments = [
        SimpleNamespace(l_a=a, l_b=b, edge_start=start, edge_end=end)
        for a, b, start, end in [(0, 2, 0, 2), (2, 0, 2, 3), (1, 2, 3, 4)]
    ]
    plan = _ViaTransfer.build([SimpleNamespace(segments=segments)], active)
    assert plan.transfer(np.array([1 + 4j, 2, 3 + 4j, 12j])) == (0, 5)
    assert plan.transfer(np.array([0, 0, 0, 12j])) == (12, 12)
    assert plan.transfer(np.array([1 + 4j, 2, 0, 12j])) == (5, 5)


def test_geodesic_precompute_and_demand_share_exact_seeds(monkeypatch):
    scene = object.__new__(geometry._FastCopperScene)
    keys = [("GND", "L1"), ("GND", "L2")]
    scene.fill = {key: box(0, 0, 2, 2) for key in keys}
    scene._dist_cache = {}
    scene.grid = SimpleNamespace(shape=(2, 2), pixel_mm=0.1)
    Via = namedtuple("Via", "net x_mm y_mm drill_mm pad_mm")
    scene.connected = {Via("GND", x, 1, 0.2, 0.4): ("L1", "L2") for x in (1, 2.4)}
    scene.mask = lambda key: np.ones((2, 2), bool)
    scene.entries = lambda key, via, source: (np.array([[0, 0]]), np.zeros(1))
    calls = []

    def measure(mask, rc, pitch, initial_offsets):
        calls.append(len(rc))
        return np.zeros_like(mask, dtype=float)

    monkeypatch.setattr(geometry, "geodesic_distance_mm", measure)
    scene.precompute_ground_distances(keys)
    for key in keys:
        assert not np.any(scene.distances(key))
    assert calls == [1, 1]
