"""Copper raster/graph parity against the scalar kernels and whole-board reuse.

Run with pytest -s -k large_board for the synthetic multi-layer timing comparison.
Wall times are reported, never used to decide correctness on a busy machine.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier, Lock
from time import perf_counter

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from eprjphys.core import performance_mode
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.solvers import mesh_25d as mesh
from eprjphys.solvers import raster_ops as ops
from eprjphys.solvers import thermal_25d as thermal
from eprjphys.solvers.dc_ir_25d import TerminalSpec
from eprjphys.solvers.mesh_25d import BoardDiscretization, CopperMesh, LayerCopperSpec
from eprjphys.solvers.return_path import ReturnPathIssueKind, scan_board_return_paths


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    reset_default_tracker()
    yield
    reset_default_tracker()


@pytest.fixture
def three_workers(monkeypatch):
    # Exercise the same performance scope even on single-CPU CI runners.
    original = performance_mode.compute_performance_budget

    def budget(*args, **kwargs):
        return replace(original(*args, **kwargs), cpu_threads=3)

    monkeypatch.setattr(performance_mode, "compute_performance_budget", budget)
    limits = []

    class Pool(ThreadPoolExecutor):
        def __init__(self, *, max_workers, **kwargs):
            limits.append(max_workers)
            super().__init__(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(ops, "ThreadPoolExecutor", Pool)
    return limits


def _outline(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _stack(n):
    return [StackupLayer(f"L{i}", i, "copper", 35e-6) for i in range(n)]


def _scalar_mask(spec, x, y, dx, dy):
    """Reconstruct the pre-vectorization union, feature recovery and antipad rules."""
    polygons = [mesh._to_polygon_geom(g) for g in spec.polygons]
    void = unary_union([mesh._to_polygon_geom(g) for g in spec.antipads])
    parts = [*polygons, *(mesh._trace_to_polygon(t) for t in spec.traces)]
    copper = unary_union(parts)
    if not void.is_empty:
        copper = mesh._extract_polygonal(copper.difference(void))
    mask = mesh._rasterize_geometry(copper, x, y, dx, dy)
    for poly in polygons:
        x0, y0, x1, y1 = poly.bounds
        if x1 - x0 < 2 * dx or y1 - y0 < 2 * dy:
            clipped = (
                mesh._extract_polygonal(poly.difference(void)) if poly.intersects(void) else poly
            )
            if not clipped.is_empty:
                mesh._rasterize_part_boxes(clipped, mask, x, y, dx, dy)
    cut = np.zeros_like(mask)
    for trace in spec.traces:
        ends = mesh._trace_endpoints(trace)
        clipped = not void.is_empty and (ends is None or LineString(ends).intersects(void))
        mesh._rasterize_trace_supercover(trace, cut if clipped else mask, x, y, dx, dy)
    return mask | (cut & ~mesh._rasterize_geometry(void, x, y, dx, dy))


def test_read_only_index_filters_true_hits_and_handles_empty_layers():
    holes = [box(4, 4, 6, 6), box(9, 0, 11, 2)]
    plane = box(0, 0, 8, 8).difference(holes[0]).union(holes[1])
    index = ops.LayerSpatialIndex(shapely.get_parts(plane), plane=plane)
    holes.clear()
    assert shapely.is_prepared(plane)
    assert not index.geometries.flags.writeable
    with pytest.raises(ValueError, match="read-only"):
        index.geometries[0] = Point(1, 2)
    pts = shapely.points([5, 4, 10, 22], [5, 5, 1, 0])
    np.testing.assert_array_equal(index.intersects(pts), [False, True, True, False])
    np.testing.assert_array_equal(ops.LayerSpatialIndex([]).intersects(pts), [False] * 4)


def test_antipad_and_reference_overlays_use_only_intersecting_parts(monkeypatch):
    x = 3.0 * np.arange(1024)
    plane = shapely.multipolygons(shapely.box(x, 0.0, x + 1.0, 1.0))
    parts = shapely.get_parts(plane)
    index = ops.LayerSpatialIndex(parts, plane=plane)
    pads = np.array([box(-1, 0.2, 3.5, 0.4), box(6.5, -0.1, 7.2, 0.3), box(4.1, 0, 4.2, 1)])
    lines = shapely.linestrings([[(-1, 0.5), (4, 0.5)], [(6.3, 0.5), (7.3, 0.5)]])
    expected_pads = shapely.difference(pads, plane)
    expected_lines = shapely.difference(lines, plane)
    difference = shapely.difference
    sizes = []

    def check_size(geoms, cutters, **kwargs):
        sizes.extend(shapely.get_num_geometries(cutters))
        return difference(geoms, cutters, **kwargs)

    monkeypatch.setattr(shapely, "difference", check_size)
    assert shapely.equals(index.subtract_polygon_parts(pads), expected_pads).all()
    assert shapely.equals(index.subtract_plane(lines), expected_lines).all()
    assert sizes == [2, 1, 2, 1]


def test_tiled_center_sampling_matches_full_grid_at_seams(three_workers):
    x = (np.arange(515) + 0.5) * 0.2 - 1.6
    y = (np.arange(259) + 0.5) * 0.3 - 1.2
    # Holes and small components lie exactly on tile seams or cell centers.
    pour = box(x[2], y[2], x[511], y[254]).difference(Point(x[256], y[128]).buffer(3.5))
    geoms = [
        pour,
        unary_union([box(3.1, 2.7, 3.14, 42.4), box(x[256], y[128], x[256] + 0.02, y[128] + 0.01)]),
        Polygon(),
        Point(x[64] + 0.1, y[77]),
        shapely.GeometryCollection([Point(2, 5), shapely.MultiPoint([(1, 2), (9, 4)])]),
    ]
    expected = np.stack([mesh._rasterize_geometry(g, x, y, 0.2, 0.3) for g in geoms])
    with performance_budget_scope(False):
        actual = ops.rasterize_layers_parallel(geoms, x, y, 0.2, 0.3)
        np.testing.assert_array_equal(expected, actual)
    assert not three_workers
    with performance_budget_scope(True):
        for tile in (64, 113, 256):
            actual = ops.rasterize_layers_parallel(geoms, x, y, 0.2, 0.3, tile_size=tile)
            np.testing.assert_array_equal(expected, actual)
    assert max(three_workers) == 3
    assert not actual[2].any()


def test_batch_supercover_preserves_each_dda_path_not_just_the_union(monkeypatch):
    rng = np.random.default_rng(502)
    dx, dy = 0.2, 0.3
    x, y = (np.arange(113) + 0.5) * dx - 4.4, (np.arange(93) + 0.5) * dy - 5.7
    segments = rng.uniform((-5, -7), (20, 24), (512, 2, 2))
    segments[:32, 1, 1] = segments[:32, 0, 1]
    segments[32:64, 1, 0] = segments[32:64, 0, 0]
    segments[64:72, 1] = segments[64:72, 0]
    segments[72:76] = [
        [(0, 0), (12, 18)],
        [(12, 18), (0, 0)],
        [(0, 18), (12, 0)],
        [(12, 0), (0, 18)],
    ]
    monkeypatch.setattr(ops, "_BATCH", 251)
    paths = np.zeros((len(segments), len(y), len(x)), dtype=bool)
    for ids, r, c in ops.supercover_cells(segments, x, y, dx, dy):
        paths[ids, r, c] = True
    for trace, actual in zip(segments, paths, strict=True):
        reference = np.zeros_like(actual)
        mesh._rasterize_trace_supercover((*trace, 0.04), reference, x, y, dx, dy)
        np.testing.assert_array_equal(reference, actual)
    expected = paths.any(axis=0)
    expected[0, 0] = True
    mask = np.zeros_like(expected)
    mask[0, 0] = True
    assert ops.rasterize_traces_supercover_batch(segments, mask, x, y, dx, dy) is mask
    np.testing.assert_array_equal(mask, expected)


def test_mixed_antipads_islands_and_narrow_trace_scaling(three_workers):
    specs = []
    for i in range(4):
        traces = [
            TraceSegment("V", f"L{i}", (1, 1.125 + j), (32, 1.125 + j + 0.25 * (j % 2)), 0.08)
            for j in range(17)
        ]
        traces.extend(
            [
                ((1.2, 19.3), (32.8, 19.3), 0.06),
                ((2.5, 22.5), (2.5, 22.5), 0.25),
                LineString([(2, 25), (3, 27), (4, 25)]),
            ]
        )
        specs.append(
            LayerCopperSpec(
                name=f"L{i}",
                thickness_m=35e-6,
                polygons=[
                    box(0.5, 0.5, 2, 18.1),
                    box(31, 0.5, 33, 18),
                    (35, 25, 0.025),
                    box(5, 22.05, 17, 22.15),
                ],
                traces=traces,
                antipads=[(8, 19.15, 0.1), (8, 1.125, 0.75), (7, 22.10, 0.6)],
            )
        )
    params = dict(dx_mm=0.25, dy_mm=0.25, bounds_mm=(0, 0, 36, 29))
    with performance_budget_scope(True):
        result = CopperMesh.from_specs(specs, **params)
    x, y = result.x_coords_mm, result.y_coords_mm
    masks = np.stack([_scalar_mask(spec, x, y, 0.25, 0.25) for spec in specs])
    oracle = CopperMesh.from_specs(
        [
            LayerCopperSpec(spec.name, 35e-6, copper_mask=m)
            for spec, m in zip(specs, masks, strict=True)
        ],
        **params,
    )
    assert max(three_workers) == 3
    assert result.n_comp == oracle.n_comp > 4
    for key in ("copper_mask", "cell_id", "labels", "u_x", "u_y", "v_x", "v_y"):
        np.testing.assert_array_equal(getattr(result, key), getattr(oracle, key))
    assert not result.copper_mask[:, 4, 32].any()  # cut across the first trace
    assert result.copper_mask[:, 77, 32].all()  # neighboring void shares a cell, not the line
    assert result.conductance_scale[0, 4, 16] == pytest.approx(0.08 / 0.25)
    with performance_budget_scope(False):
        serial = CopperMesh.from_specs(specs, **params)
    for key in ("copper_mask", "labels", "geom_x", "geom_y", "conductance_scale"):
        np.testing.assert_array_equal(getattr(result, key), getattr(serial, key))


def _coupon():
    return BoardGeometry(
        name="test_geometry",
        stackup=_stack(3),
        outline=BoardOutline(_outline(0, 0, 20, 10)),
        polygons=[
            CopperPolygon("GND", layer, _outline(0, 0, 20, 10), (_outline(2, 2, 3, 3),))
            for layer in ("L0", "L1", "L2")
        ],
        traces=[
            TraceSegment("P", "L0", (1.25, 2.25), (18.25, 2.25), 0.1),
            TraceSegment("S", "L0", (1.25, 2.36), (8.25, 2.36), 0.08),
            TraceSegment("S", "L0", (2.5, 2.36), (2.5, 5.5), 0.08),
        ],
        pads=[
            Pad("J1", "1", "P", "L0", 1.25, 2.25, 0.6, 1),
            Pad("J2", "1", "P", "L0", 18.25, 2.25, 0.6, 1),
            Pad(
                "J3",
                "1",
                "S",
                "L1",
                2.5,
                2.5,
                0.15,
                0.15,
                copper_polygons=(CopperPolygon("S", "L1", _outline(2.2, 2.1, 2.4, 2.4)),),
            ),
        ],
        vias=[
            Via("S", 10.25, 6.25, 0.3, 1.0, "L2", "L1"),
            Via("GND", 4.25, 6.25, 0.3, 0.6, "L0", "L2"),
            Via("S", 25, 3, 0.3, 0.6, "L0", "L2"),
        ],
    )


def _legacy_fill(board, grid, solved=None):
    return thermal._rasterize_board_copper_fill(
        board,
        tuple(layer.name for layer in board.copper_layers()),
        grid.x_coords_mm,
        grid.y_coords_mm,
        grid.dx_mm,
        grid.dx_mm,
        solved,
    )


def test_concurrent_first_use_one_build_per_key_and_solved_overlays(monkeypatch):
    board = _coupon()
    grid = BoardDiscretization(board, 0.5)
    calls = {"mesh": 0, "fill": 0, "index": 0}
    guard = Lock()
    barrier = Barrier(12)

    def counted(name, f):
        def wrapped(*args, **kwargs):
            with guard:
                calls[name] += 1
            return f(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(mesh, "_BoardGeometryIndex", counted("index", mesh._BoardGeometryIndex))
    monkeypatch.setattr(grid, "_build_ownership", counted("fill", grid._build_ownership))
    monkeypatch.setattr(
        CopperMesh, "from_specs", staticmethod(counted("mesh", CopperMesh.from_specs))
    )

    def request(i):
        barrier.wait(timeout=10)
        if i % 3 == 0:
            return grid.board_copper_fill()
        return grid.copper("P" if i % 3 == 1 else "GND")

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(request, range(12)))
    for i, value in enumerate(results):
        assert value is results[i % 3]
    base, power, gnd = results[:3]
    np.testing.assert_array_equal(base, _legacy_fill(board, grid))
    assert not base.flags.writeable
    assert not gnd.copper_mask.flags.writeable
    assert gnd.copper_mask[0, 13, 21] and not gnd.copper_mask[1:, 13, 21].any()
    mappings = [{"P": power}, {"GND": gnd}, {"P": power, "GND": gnd}]
    refs = [_legacy_fill(board, grid, s) for s in mappings]
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(grid.board_copper_fill, mappings * 5))
    for i, result in enumerate(results):
        np.testing.assert_array_equal(result, refs[i % 3])
        assert not result.flags.writeable
    # Two thin horizontal traces and part of a vertical branch share one clearance cell.
    assert refs[2][0, 5, 6] == pytest.approx((0.5 * (0.1 + 0.08) + 0.04 * 0.1) / 0.25)
    # The blind via drill removes copper only on its physical span, even on a plane.
    annulus = 1 - Point(0, 0).buffer(0.15, quad_segs=16).area / 0.25
    np.testing.assert_allclose(base[:, 13, 21], [1, annulus, annulus])
    for ref in refs:
        np.testing.assert_array_equal(ref, base)
    assert calls == {"mesh": 2, "fill": 1, "index": 1}
    assert grid.board_copper_fill() is base
    with pytest.raises(ValueError, match="lattices"):
        grid.board_copper_fill({"P": replace(power, dx_mm=0.4)})
    board.traces.clear()
    with pytest.raises(ValueError, match="changed"):
        grid.check_board(board)


def test_retry_after_failed_construction(monkeypatch):
    grid = BoardDiscretization(_coupon(), 0.5)

    def failing(*args, **kwargs):
        raise RuntimeError("simulated interruption")

    with monkeypatch.context() as mp:
        mp.setattr(grid, "_build_ownership", failing)
        mp.setattr(CopperMesh, "from_specs", failing)
        with pytest.raises(RuntimeError):
            grid.copper("P")
        with pytest.raises(RuntimeError):
            grid.board_copper_fill()
    assert grid.copper("P") is grid.copper("P")
    assert grid.board_copper_fill() is grid.board_copper_fill()


@pytest.mark.parametrize("use_cache", [False, True])
def test_coupled_solver_uses_cached_ownership_without_legacy_raster(monkeypatch, use_cache):
    board = _coupon()
    # Like unshared board solves, use the clipped cut-cell operator.
    grid = BoardDiscretization(board, 0.5, use_cut_cells=True)
    kwargs = dict(
        sources=[TerminalSpec("src", "L0", (1.25, 2.25), voltage_v=3.3)],
        sinks=[TerminalSpec("load", "L0", (18.25, 2.25), current_a=0.2)],
        use_cache=use_cache,
        solver="spsolve",
        max_iter=3,
    )
    solve = thermal.solve_coupled_electro_thermal_from_board
    baseline = solve(board, "P", bounds_mm=grid.bounds_mm, **kwargs)
    grid.board_copper_fill()

    def fail(*args, **kwargs):
        pytest.fail("geometry was rasterized a second time")

    monkeypatch.setattr(thermal, "_rasterize_board_copper_fill", fail)
    monkeypatch.setattr(grid, "_build_ownership", fail)
    shared = solve(board, "P", discretization=grid, **kwargs)
    np.testing.assert_allclose(
        shared.thermal_result.temperature_c,
        baseline.thermal_result.temperature_c,
        rtol=0,
        atol=1.0e-10,
    )
    assert shared.joule_power_w == pytest.approx(baseline.joule_power_w, abs=1e-14)


def _return_coupon():
    return BoardGeometry(
        name="mixed_references",
        stackup=_stack(6),
        polygons=[
            CopperPolygon(
                "GND",
                "L1",
                _outline(0, 0, 45, 32),
                # A bare slot and a compact opening around the buried VCC via.
                (_outline(18, 7, 22, 13), _outline(36.65, 9.65, 37.35, 10.35)),
            ),
            CopperPolygon("GND", "L1", _outline(48, 0, 65, 32)),
            CopperPolygon("GND", "L3", _outline(0, 0, 65, 32), (_outline(26, 3, 34, 7),)),
        ],
        traces=[
            TraceSegment(
                f"CLK_{i % 3}",
                "L0" if i % 4 else "L2",
                (1, 1 + (i % 120) * 0.25),
                ((63 if i % 19 == 0 else 17), 1 + (i % 120) * 0.25),
                (0.18, 0.18001, 0.24, 0.0)[i % 4],
            )
            for i in range(650)
        ]
        + [
            TraceSegment("CLK_0", "L0", (1, 10), (40, 10), 0.18),
            TraceSegment("CLK_2", "L0", (20, 13), (20, 13), 0.18),
            TraceSegment("CLK_0", "L5", (0, 0), (1, 1), 0.12),
            TraceSegment("CLK_0", "L0", (82, 34), (83, 35), 0.12),
            TraceSegment("SKIP", "L0", (2, 2), (65, 2), 0.18),
        ],
        vias=[
            Via("CLK_0", 8, 2, 0.3, 0.55, "L0", "L5"),
            Via("VCC", 37, 10, 0.25, 0.5, "L1", "L2"),
        ],
    )


@pytest.mark.parametrize("require_all", [False, True])
def test_return_audit_keeps_width_buckets_stable_ties_and_layer_order(three_workers, require_all):
    board = _return_coupon()
    options = dict(
        high_speed_nets=["CLK_0", "CLK_1", "CLK_2"],
        field_frequency_hz=None,
        transition_metric="euclidean",
        require_all_stripline_refs=require_all,
    )
    with performance_budget_scope(False):
        reference = scan_board_return_paths(board, **options)
    assert {item.kind for item in reference.crossings} == set(ReturnPathIssueKind)
    (void,) = [c for c in reference.crossings if c.kind == ReturnPathIssueKind.ANTIPAD_VOID]
    (via,) = void.antipad_vias
    assert (via.net, via.ref_layer, via.x_mm, via.y_mm) == ("VCC", "L1", 37, 10)
    assert (void.net, void.layer, void.ref_layer) == ("CLK_0", "L0", "L1")
    assert void.length_mm == pytest.approx(0.7 + 0.18)
    assert reference.reference_layer_map["L2"] == ("L1", "L3")
    eligible = [
        t for t in board.traces if t.net in options["high_speed_nets"] and t.start_mm != t.end_mm
    ]
    for trace, result in zip(eligible, reference.trace_results, strict=True):
        assert (result.net, result.layer) == (trace.net, trace.layer)
        if trace.end_mm[0] == 63 and trace.start_mm[1] >= 14:
            # Away from the holes, only the 3 mm split on L1 affects these traces.
            # L3 bridges it for L2 unless both stripline references are required.
            bridged = trace.layer == "L2" and not require_all
            expected = 0.0 if bridged else 3.0 + trace.width_mm
            assert result.uncovered_length_mm == pytest.approx(expected, abs=1e-9)
    assert not three_workers
    with performance_budget_scope(True):
        for _ in range(3):
            assert scan_board_return_paths(board, **options) == reference
    assert 1 < max(three_workers) <= 3


def test_missing_reference_preserves_short_uncovered_traces(three_workers):
    board = BoardGeometry(name="unreferenced", stackup=_stack(2))
    board.traces = [
        TraceSegment("CLK", "L0", (0.0, 0.0), (length, 0.0), 0.2)
        for length in (0.0, 1.0e-10, 1.0e-7, 1.0)
    ] * 32
    options = dict(high_speed_nets=["CLK"], field_frequency_hz=None, min_gap_mm=0.0)
    with performance_budget_scope(False):
        raw = scan_board_return_paths(board, **options, merge_radius_mm=0.0)
        merged = scan_board_return_paths(board, **options)
    # Below 1e-9 mm the trace is degenerate. All longer spans are fully uncovered.
    assert [r.uncovered_length_mm for r in raw.trace_results] == [1.0e-7, 1.0] * 32
    assert all(r.coverage_ratio == 0 and len(r.crossings) == 1 for r in raw.trace_results)
    assert len(raw.crossings) == 64
    assert sorted(c.length_mm for c in raw.crossings) == [1.0e-7] * 32 + [1.0] * 32
    # Default grouping collapses repeated triggers without altering per-trace evidence.
    assert merged.trace_results == raw.trace_results
    (finding,) = merged.crossings
    assert finding.kind == ReturnPathIssueKind.SPLIT_CROSSING
    assert finding.merged_count == len(raw.crossings)
    with performance_budget_scope(True):
        assert scan_board_return_paths(board, **options, merge_radius_mm=0.0) == raw
        assert scan_board_return_paths(board, **options) == merged


def test_prepared_geos_objects_never_shared_between_tile_workers(three_workers, monkeypatch):
    # GEOS builds lazy native indexes even for read-only predicates. A first
    # simultaneous lookup on one prepared polygon used to fault on Windows.
    from threading import get_ident

    xs = np.arange(384) + 0.5
    holes = [Point(x, 130).buffer(3) for x in range(8, 380, 11)]
    pour = box(2, 2, 381, 381).difference(unary_union(holes))
    expected = mesh._rasterize_geometry(pour, xs, xs, 1, 1)
    original = shapely.contains_xy
    private = {}
    barrier = Barrier(3)

    def observe(geom, *args, **kwargs):
        if get_ident() not in private:
            private[get_ident()] = geom
            barrier.wait(timeout=10)
        return original(geom, *args, **kwargs)

    monkeypatch.setattr(shapely, "contains_xy", observe)
    with performance_budget_scope(True):
        result = ops.rasterize_layers_parallel([pour], xs, xs, 1, 1, tile_size=96)
    assert three_workers == [3]
    assert len({id(geom) for geom in private.values()}) == 3
    np.testing.assert_array_equal(result[0], expected)


def test_tiling_caps_prepared_replicas_under_memory_pressure(three_workers, monkeypatch):
    xs = np.arange(384) + 0.5
    pour = Point(192, 192).buffer(182, quad_segs=1024)
    expected = mesh._rasterize_geometry(pour, xs, xs, 1, 1)
    with performance_budget_scope(True) as budget:
        tiny = replace(budget, available_ram_mb=1)
        monkeypatch.setattr(ops, "current_performance_budget", lambda: tiny)
        actual = ops.rasterize_layers_parallel([pour], xs, xs, 1, 1, tile_size=64)
    # Tiling continues, but no concurrent native duplicates are built.
    assert not three_workers
    np.testing.assert_array_equal(actual[0], expected)


def test_parallel_cut_cells_preserve_split_pieces_and_operator(three_workers):
    # Split one cell into disconnected slivers; the thermal area and the two
    # branch owners must survive conversion to ordered layer-local maps.
    layers = [
        LayerCopperSpec(
            f"L{i}",
            35e-6,
            polygons=[box(2.1, 2.15, 5.4, 3.8), box(5.6, 2.15, 8.7, 3.8)],
        )
        for i in range(4)
    ]
    kwargs = dict(dx_mm=1.0, dy_mm=1.0, bounds_mm=(0, 0, 128, 128), use_cut_cells=True)
    with performance_budget_scope(False):
        reference = CopperMesh.from_specs(layers, **kwargs)
    with performance_budget_scope(True):
        actual = CopperMesh.from_specs(layers, **kwargs)
    assert max(three_workers) == 3
    assert actual.n_comp == reference.n_comp == 8
    assert actual.split_cells and actual.split_cells == reference.split_cells
    for name in ("labels", "node_area_mm2", "dc_geom", "dc_u", "dc_v", "dc_owner", "copper_mask"):
        np.testing.assert_array_equal(getattr(actual, name), getattr(reference, name))


def test_barrels_and_snapshot_handle_boundary_bins_and_mutable_input():
    board = _coupon()
    # Inputs from some importers are mutable point lists rather than tuples.
    board.traces[0] = replace(board.traces[0], start_mm=[1.25, 2.25])
    board.vias = [Via("P", 0.0, 0.0, 0.3, 0.6, "L0", "L2")]
    board.pads = [
        Pad("J", str(i), "P", "Multi-Layer", x, 0.0, 0.6, 0.6, drill_mm=0.3)
        for i, x in enumerate((-0.049, 0.05, 0.099, 0.151, 0.152))
    ]
    _, vias = mesh.build_board_layer_specs(board, "P")
    assert [v.x_mm for v in vias] == [0.0, 0.05, 0.151]
    grid = BoardDiscretization(board, 0.5)
    grid.check_board(board)
    board.traces[0].start_mm[0] = 1.75
    with pytest.raises(ValueError, match="changed"):
        grid.check_board(board)


def test_telemetry_bucketed_once_and_opt_out(monkeypatch, tmp_path, three_workers):
    from eprjphys.core.telemetry import get_telemetry_tracker

    for key in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    tracker = get_telemetry_tracker()
    board = _return_coupon()

    def exercise():
        grid = BoardDiscretization(board, 0.5)
        with performance_budget_scope(True):
            grid.board_copper_fill()
            grid.board_copper_fill()
            grid.copper("GND")
            grid.copper("GND")
            scan_board_return_paths(
                board,
                ["CLK_0", "CLK_1", "CLK_2"],
                field_frequency_hz=None,
                transition_metric="euclidean",
            )

    exercise()
    events = tracker.spool.read_recent_events()
    names = [event["event"] for event in events]
    for stage in ("solver.copper_raster", "solver.copper_ownership", "solver.return_planes"):
        assert names.count(stage) == 1
    assert "items_bucket" in str(events)
    for private in (str(tmp_path), board.name, "CLK_0", "GND", "x_mm", "y_mm"):
        assert private not in str(events)
    count = tracker.spool.pending_count()
    for key, value in (("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")):
        monkeypatch.setenv(key, value)
        exercise()
        assert tracker.spool.pending_count() == count
        monkeypatch.delenv(key)


def _large_board():
    """Eight copper layers, 160 signal nets and through-hole clearances."""
    board = BoardGeometry(
        name="multi", stackup=_stack(8), outline=BoardOutline(_outline(0, 0, 132, 100))
    )
    nets = []
    for k in range(4):
        signal = f"L{2 * k}"
        plane = f"L{2 * k + 1}"
        board.polygons.append(
            CopperPolygon("GND", plane, _outline(0, 0, 132, 100), (_outline(62, 22, 68, 24),))
        )
        for row in range(40):
            net = f"BUS_{k}_{row}"
            nets.append(net)
            y = 1.5 + 2.5 * row
            for col in range(64):
                x = 2 + col * 2
                board.traces.append(
                    TraceSegment(
                        net,
                        signal,
                        (x, y + 0.2 * (col % 2)),
                        (x + 2, y + 0.2 * ((col + 1) % 2)),
                        0.15,
                    )
                )
            board.pads.extend(
                [Pad(f"U{k}", str(row), net, signal, x, y, 0.65, 0.75) for x in (2, 130)]
            )
        for j in range(32):
            board.vias.append(Via("VCC", 9 + 3 * j, 20 + 19 * k, 0.3, 0.6, "L0", "L7"))
    return board, nets


def test_large_board_end_to_end_masks_and_audit(capsys):
    board, nets = _large_board()
    assert len(board.traces) >= 10_000

    def run(parallel):
        with performance_budget_scope(parallel):
            start = perf_counter()
            space = BoardDiscretization(board, 0.4, max_grid_cells=1_000_000)
            gnd = space.copper("GND")
            solved = {"GND": gnd}
            cold = (
                space.board_copper_fill(solved) if parallel else _legacy_fill(board, space, solved)
            )
            mid = perf_counter()
            report = scan_board_return_paths(
                board, nets, field_frequency_hz=None, transition_metric="euclidean"
            )
            end = perf_counter()
            return (gnd, cold, report, mid - start, end - mid)

    serial = run(False)
    parallel = run(True)
    np.testing.assert_array_equal(parallel[0].copper_mask, serial[0].copper_mask)
    np.testing.assert_array_equal(parallel[0].labels, serial[0].labels)
    np.testing.assert_array_equal(parallel[1], serial[1])
    assert parallel[2] == serial[2]
    assert len(parallel[2].trace_results) == len(board.traces)
    assert parallel[2].crossings
    with capsys.disabled():
        for name, result in (("serial+legacy fill", serial), ("parallel+shared fill", parallel)):
            print(
                f"\n8-layer/{len(board.traces)} traces, {name}: "
                f"mesh+fill {result[3]:.4f} s, return geometry {result[4]:.4f} s, "
                f"total {sum(result[3:]):.4f} s"
            )


def test_polygon_cell_areas_handles_zero_ring_and_empty_inputs():
    dx, dy = 0.5, 0.25
    x = np.arange(4, dtype=np.float64) * dx + 0.5 * dx
    y = np.arange(3, dtype=np.float64) * dy + 0.5 * dy
    geoms = [
        Polygon(),
        Point(0.5, 0.25),
        LineString([(0.1, 0.1), (1.5, 0.6)]),
        shapely.GeometryCollection([Point(0.2, 0.2), LineString([(0.0, 0.0), (1.0, 0.5)])]),
    ]
    expected = np.zeros((len(y), len(x)), dtype=np.float64)
    for geom in geoms:
        perim_direct = np.zeros_like(expected)
        direct = ops.polygon_cell_areas(
            geom, 0.0, 0.0, dx, dy, len(y), len(x), perimeter_mm=perim_direct
        )
        assert direct.dtype == np.float64
        np.testing.assert_array_equal(direct, expected)
        np.testing.assert_array_equal(perim_direct, expected)

        perim_mesh = np.zeros_like(expected)
        wrapped = mesh._polygon_cell_areas(geom, x, y, dx, dy, perimeter_mm=perim_mesh)
        assert wrapped.dtype == np.float64
        np.testing.assert_array_equal(wrapped, expected)
        np.testing.assert_array_equal(perim_mesh, expected)

    # Zero-sized grids return empty float64 arrays without indexing errors.
    empty_x = np.empty(0, dtype=np.float64)
    assert ops.polygon_cell_areas(box(0, 0, 1, 1), 0.0, 0.0, dx, dy, 0, 4).shape == (0, 4)
    assert mesh._polygon_cell_areas(box(0, 0, 1, 1), empty_x, y, dx, dy).shape == (3, 0)


def test_polygon_cell_areas_matches_reference_area_and_perimeter_with_holes_and_tilted_edges():
    dx, dy = 0.5, 0.5
    x0, y0 = 0.0, 0.0
    nx, ny = 10, 8
    x = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * dx
    y = y0 + (np.arange(ny, dtype=np.float64) + 0.5) * dy

    # Polygon with an interior hole plus a tilted triangle in a MultiPolygon.
    outer = Polygon([(0.5, 0.5), (3.5, 0.5), (3.5, 3.5), (0.5, 3.5)])
    hole = Polygon([(1.25, 1.25), (2.25, 1.25), (2.25, 2.25), (1.25, 2.25)])
    tilted = Polygon([(3.75, 0.25), (4.75, 1.25), (3.75, 2.75)])
    geom = unary_union([outer.difference(hole), tilted])

    perim_direct = np.zeros((ny, nx), dtype=np.float64)
    area_direct = ops.polygon_cell_areas(
        geom, x0, y0, dx, dy, ny, nx, perimeter_mm=perim_direct
    )
    perim_mesh = np.zeros((ny, nx), dtype=np.float64)
    area_mesh = mesh._polygon_cell_areas(geom, x, y, dx, dy, perimeter_mm=perim_mesh)

    np.testing.assert_allclose(area_direct, area_mesh, atol=1e-14)
    np.testing.assert_allclose(perim_direct, perim_mesh, atol=1e-14)

    # Without perimeter_mm, cell areas must be identical.
    area_no_perim = ops.polygon_cell_areas(geom, x0, y0, dx, dy, ny, nx)
    np.testing.assert_allclose(area_direct, area_no_perim, atol=1e-14)

    # Compare per-cell coverage against exact Shapely cell intersections.
    expected_area = np.zeros((ny, nx), dtype=np.float64)
    for r in range(ny):
        for c in range(nx):
            cell = box(x0 + c * dx, y0 + r * dy, x0 + (c + 1) * dx, y0 + (r + 1) * dy)
            expected_area[r, c] = geom.intersection(cell).area / (dx * dy)
    np.testing.assert_allclose(area_direct, expected_area, atol=1e-12)

    # Total integrated perimeter matches the exact exterior + hole + triangle boundary length.
    expected_total_perim = outer.length + hole.length + tilted.length
    assert float(perim_direct.sum()) == pytest.approx(expected_total_perim, rel=1e-12, abs=1e-12)

    # Verify sidewall attribution on grid-aligned exterior edges (x=0.5 belongs to col=1, not col=0)
    # and hole edges (interior of hole at [1.25, 2.25]^2 has no boundary in its empty interior).
    assert perim_direct[:, 0].sum() == pytest.approx(0.0, abs=1e-12)
    assert perim_direct[1:7, 1].sum() >= 3.0 - 1e-12
    assert perim_direct[3, 3] == pytest.approx(0.0, abs=1e-12)

