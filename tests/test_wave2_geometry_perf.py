"""Exact geometry regressions with operation counts independent of CPU load."""

from dataclasses import fields

import numpy as np
import pytest
import shapely
from shapely.geometry import Point, box

from eprjphys.core.ir import BoardGeometry, Pad, TraceSegment, Via
from eprjphys.solvers import mesh_25d as mesh
from eprjphys.solvers.decap_mounting import MountingIndex


def test_landing_tree_preserves_net_depth_ties_and_window_order():
    board = BoardGeometry("landing")
    z = {"top": 0, "near": 0.2, "far": 1.3}
    for x in range(70):
        board.vias.append(Via("G", x, 0, 0.25, 0.5, "top", "far"))
        # The axis misses the via. Its buffered copper overlaps the ring.
        board.traces.append(TraceSegment("G", "near", (x, 0.3), (x, 0.6), 0.25))
    board.vias.extend(
        [
            Via("G", 71, 0, 0.25, 0.5, "top", "near"),  # blind
            Via("G", 72, 0, 0.25, 0.5, "top", "far"),
            Via("V", 2, 1, 0.25, 0.5, "top", "near"),
            Via("G", 3, 0, 0.2, 0.6, "top", "near"),  # same depth, first wins
        ]
    )
    board.traces.extend(
        [
            TraceSegment("G", "far", (71, 0), (72, 0), 0.2),
            TraceSegment("V", "near", (71, 0), (72, 0), 0.2),
        ]
    )
    fast = MountingIndex(board, z)
    full = MountingIndex(board, z)
    full._layer("G", "near")
    expected = full._contacts("G", "top")
    contacts = fast._contacts("G", "top")
    assert list(contacts.items()) == list(expected.items())
    assert contacts[3, 0][2] is board.vias[3]
    assert (71, 0) not in contacts and contacts[72, 0][1] == "far"
    assert ("G", "near") not in fast._copper  # no full-layer union
    pad = Pad("C1", "1", "G", "top", 4, 0, 0.4, 0.4)
    full._landing_trees.clear()
    assert list(fast._window(pad)[1].items()) == list(full._window(pad)[1].items())
    assert fast._layer("G", "near")[1].wkb == full._layer("G", "near")[1].wkb


def test_tangency_is_not_contact():
    board = BoardGeometry("tangent")
    board.traces = [
        TraceSegment("N", "B", (i - 0.25, 0.375), (i + 0.25, 0.375), 0.25) for i in range(64)
    ]
    board.vias = [Via("N", 0, 0, 0.25, 0.5, "T", "B")]
    assert not MountingIndex(board, {"T": 0, "B": 1})._contacts("N", "T")


def test_shared_voids_and_identical_cuts_are_computed_once(monkeypatch):
    sheet = box(0, 0, 5, 4)
    through = Point(1, 1).buffer(0.33)
    slot = box(2.2, 1.2, 2.35, 3.7)
    blind = Point(4, 2).buffer(0.4)
    layers = [
        mesh.LayerCopperSpec(str(i), (i + 1) * 17e-6, [sheet], antipads=holes)
        for i, holes in enumerate(([through, slot], [through, slot], [through, slot, blind]))
    ]
    calls = []
    for name in ("_antipad_union", "discretize_layer_cut_cells"):
        original = getattr(mesh, name)

        def counted(*args, fn=original, label=name, **kwargs):
            calls.append(label)
            return fn(*args, **kwargs)

        monkeypatch.setattr(mesh, name, counted)

    def build():
        return mesh.CopperMesh.from_specs(layers, dx_mm=0.5, dy_mm=0.5, use_cut_cells=True)

    fast = build()
    assert calls.count("_antipad_union") == calls.count("discretize_layer_cut_cells") == 2
    monkeypatch.setattr(
        mesh, "_distinct_layer_map", lambda fn, groups, key, **kw: [fn(g) for g in groups]
    )
    slow = build()
    for field in fields(fast):
        value = getattr(fast, field.name)
        if isinstance(value, np.ndarray):
            np.testing.assert_array_equal(value, getattr(slow, field.name))
    assert fast.cut_cells == slow.cut_cells


def test_sparse_foil_matches_full_overlay_even_in_split_cells(monkeypatch):
    # All copper is inside one half of the grid. The first cut must still
    # preserve the coordinate sequence used to compute split-cell centroids.
    foil = shapely.MultiPolygon(
        [Point(i + 0.18, 2.15).buffer(0.17, quad_segs=6) for i in range(8)]
        + [Point(i + 0.72, 2.4).buffer(0.23, quad_segs=6) for i in range(8)]
        + [
            box(0.5, 5.3, 8.9, 7.9).difference(box(2.3, 5.4, 6.7, 6.8)),
        ]
    )
    x = np.arange(32) + 0.5
    y = np.arange(16) + 0.5
    area = mesh._polygon_cell_areas(foil, x, y, 1, 1)
    seen = []
    from eprjphys.solvers import mesh_geometry

    select = mesh_geometry._foil_window_operands

    def counted(g, windows, ids):
        result = select(g, windows, ids)
        if isinstance(result[0], np.ndarray):
            seen.append(len(result[0]))
        return result

    monkeypatch.setattr(mesh_geometry, "_foil_window_operands", counted)
    fast = mesh._foil_graph(foil, area, x, y, 1, 1)
    assert seen and len(fast.secondary_cells) >= 8
    monkeypatch.setattr(mesh_geometry, "_foil_window_operands", lambda g, w, ids: (g, w, ids))
    # The legacy bisection intersects the two 16x16 halves first.
    left = foil.intersection(box(0, 0, 16, 16))
    slow = mesh._foil_graph(left, area[:, :16], x[:16], y, 1, 1)

    # Restore global node numbering from the 16-column reference grid.
    def global_nodes(ids):
        return np.where(ids < 256, ids + 16 * (ids // 16), ids + 256)

    for key in ("u", "v", "secondary_cells"):
        np.testing.assert_array_equal(getattr(fast, key), global_nodes(getattr(slow, key)))
    for key in ("width_over_pitch", "substrate_factor"):
        np.testing.assert_array_equal(getattr(fast, key), getattr(slow, key))
    for key in ("primary_parts", "secondary_parts"):
        np.testing.assert_array_equal(
            shapely.to_wkb(getattr(fast, key)), shapely.to_wkb(getattr(slow, key))
        )


@pytest.mark.parametrize("inside", [True, False])
def test_clip_skips_redundant_box_overlay(monkeypatch, inside):
    foil = box(1.2, 1.2, 5.8, 5.8) if inside else box(40, 40, 41, 41)
    x = np.arange(32) + 0.5
    y = np.arange(16) + 0.5
    area = mesh._polygon_cell_areas(foil, x, y, 1, 1)
    # Exercise a conservative broad-phase mask that includes an empty tile.
    area[1, 24] = 1e-11

    def unexpected(*args, **kwargs):
        pytest.fail("redundant scalar GEOS intersection")

    monkeypatch.setattr(shapely.Polygon, "intersection", unexpected)
    graph = mesh._foil_graph(foil, area, x, y, 1, 1)
    assert (len(graph.u) > 0) == inside


def test_repeated_antipads_sampled_once_and_scoped_to_one_grid(monkeypatch):
    slot = box(2.2, 0, 2.8, 4)
    layers = [
        mesh.LayerCopperSpec(
            str(i),
            35e-6,
            [box(0, 0, 5, 4)],
            traces=[((0.5, 2), (4.5, 2), 0.1)],
            antipads=[slot],
        )
        for i in range(3)
    ]
    original = mesh.rasterize_layers_parallel
    samples = []

    def sample(geoms, *args, **kwargs):
        if len(geoms) == 1 and geoms[0].equals(slot):
            samples.append(geoms[0])
        return original(geoms, *args, **kwargs)

    monkeypatch.setattr(mesh, "rasterize_layers_parallel", sample)
    for pitch in (0.5, 0.25):
        grid = mesh.CopperMesh.from_specs(layers, dx_mm=pitch, dy_mm=pitch)
        assert grid.n_comp == 6
        np.testing.assert_array_equal(grid.copper_mask[0], grid.copper_mask[2])
    assert len(samples) == 2


def test_perforated_pour_localized_hole_repair_preserves_overlapping_cutouts():
    outer = tuple(box(0, 0, 30, 20).exterior.coords[:-1])
    holes = [
        tuple(
            Point(2 + (i % 8) * 3.0, 2 + (i // 8) * 3.0)
            .buffer(0.4, quad_segs=6)
            .exterior.coords[:-1]
        )
        for i in range(24)
    ]
    # Overlapping BGA antipad holes must stay subtracted, never inverted by even-parity linework.
    ov_a = Point(15.0, 10.0).buffer(0.6, quad_segs=8)
    ov_b = Point(15.45, 10.0).buffer(0.6, quad_segs=8)
    holes.extend(
        [
            tuple(ov_a.exterior.coords[:-1]),
            tuple(ov_b.exterior.coords[:-1]),
        ]
    )
    from eprjphys.core.ir import CopperPolygon
    from eprjphys.solvers.return_geometry import _clean_polygon

    cp = CopperPolygon("GND", "L1", outer, tuple(holes))
    repaired = mesh._to_polygon_geom(cp)
    cleaned_rg = _clean_polygon(cp.exterior_mm, cp.holes_mm)
    expected = box(0, 0, 30, 20).difference(
        shapely.union_all([shapely.Polygon(h) for h in holes])
    )
    assert repaired.is_valid and cleaned_rg is not None and cleaned_rg.is_valid
    assert repaired.symmetric_difference(expected).area < 1e-12
    assert cleaned_rg.symmetric_difference(expected).area < 1e-12


def test_ownership_large_perforated_polygon_matches_buffered_membership():
    from eprjphys.solvers import raster_ops as ops

    holes = [
        Point(2 + (i % 25) * 1.5, 2 + (i // 25) * 1.5).buffer(0.35, quad_segs=16)
        for i in range(300)
    ]
    plane = box(0.5, 0.5, 40.5, 22.5).difference(shapely.union_all(holes))
    assert shapely.get_num_coordinates(plane) > 8192
    x = np.arange(0.25, 41.0, 0.5)
    y = np.arange(0.25, 23.0, 0.5)
    own = ops.rasterize_ownership([(3, plane)], [], [], x, y, 0.5, 0.5)
    buf = plane.buffer(1.0e-9, quad_segs=16)
    shapely.prepare(buf)
    expected = np.where(shapely.contains_xy(buf, x[None, :], y[:, None]), 3, 0)
    np.testing.assert_array_equal(own.primary, expected)


def test_cut_cell_green_bisection_preserves_operator_on_perforated_plane():
    from eprjphys.solvers import cut_cell_2d

    holes = [Point(1.5 + i * 1.3, 2.1).buffer(0.38, quad_segs=12) for i in range(6)]
    geom = box(0.2, 0.3, 10.7, 4.4).difference(shapely.union_all(holes))
    x = np.arange(0.25, 11.0, 0.5)
    y = np.arange(0.25, 4.75, 0.5)
    disc = cut_cell_2d.discretize_layer_cut_cells(geom, x, y, 0.5, 0.5)
    area = mesh._polygon_cell_areas(geom, x, y, 0.5, 0.5)
    cell_cov = disc.full.astype(float)
    np.add.at(cell_cov, (disc.piece_rows, disc.piece_cols), disc.piece_areas_mm2 / 0.25)
    # Dropped redundant corner slivers are bounded by SLIVER_DROP_FRACTION.
    np.testing.assert_allclose(cell_cov, area, atol=cut_cell_2d.SLIVER_DROP_FRACTION)
    assert len(disc.cut_w) > 0 and np.all(np.isfinite(disc.cut_w))


def test_repair_polygon_with_self_looping_exterior_and_32_plus_holes():
    # Self-looping C-shaped exterior whose repair introduces an interior courtyard hole,
    # combined with 36 antipad holes (including overlapping holes and a hole inside the courtyard).
    self_loop_ext = [
        (0.0, 0.0),
        (40.0, 0.0),
        (40.0, 30.0),
        (0.0, 30.0),
        (0.0, 12.0),
        (8.0, 12.0),
        (8.0, 22.0),
        (16.0, 22.0),
        (16.0, 8.0),
        (8.0, 8.0),
        (8.0, 12.0),
        (0.0, 12.0),
    ]
    holes = [
        tuple(
            Point(20.0 + (i % 6) * 3.0, 4.0 + (i // 6) * 4.0)
            .buffer(0.45, quad_segs=6)
            .exterior.coords[:-1]
        )
        for i in range(36)
    ]
    # Add overlapping holes + a hole inside the courtyard void (10..14, 10..20)
    holes.append(tuple(Point(23.35, 8.0).buffer(0.45, quad_segs=6).exterior.coords[:-1]))
    holes.append(tuple(Point(12.0, 15.0).buffer(0.5, quad_segs=6).exterior.coords[:-1]))

    from eprjphys.core.ir import CopperPolygon
    from eprjphys.solvers.return_geometry import _clean_polygon

    cp = CopperPolygon("GND", "L1", tuple(self_loop_ext), tuple(holes))
    repaired = mesh._to_polygon_geom(cp)
    raw_invalid = shapely.Polygon(self_loop_ext, holes)
    assert not raw_invalid.is_valid and len(raw_invalid.interiors) >= 32
    extracted = mesh._extract_polygonal(raw_invalid)
    cleaned_rg = _clean_polygon(self_loop_ext, holes)

    from eprjphys.solvers import mesh_geometry

    ext_clean = mesh_geometry._extract_polygonal_direct(shapely.Polygon(self_loop_ext))
    assert len(ext_clean.interiors) == 1  # courtyard hole preserved!
    expected = ext_clean.difference(shapely.union_all([shapely.Polygon(h) for h in holes]))
    for actual in (repaired, extracted, cleaned_rg):
        assert actual is not None and actual.is_valid
        assert actual.symmetric_difference(expected).area < 1e-12


def test_parallel_copper_fill_and_ownership_isolate_geos_prepared_instances():
    from concurrent.futures import ThreadPoolExecutor

    from eprjphys.core.ir import CopperPolygon, StackupLayer
    from eprjphys.core.performance_mode import performance_budget_scope
    from eprjphys.solvers import raster_ops as ops

    outer = tuple(box(0.0, 0.0, 40.0, 30.0).exterior.coords[:-1])
    # >8192 vertices across twin planes so both _rasterize_board_copper_fill (without _poly_cache)
    # and rasterize_ownership exercise large-polygon sharing and through-via pad/drill sharing.
    holes = tuple(
        tuple(
            Point(2.0 + (i % 24) * 1.55, 2.0 + (i // 24) * 1.55)
            .buffer(0.35, quad_segs=20)
            .exterior.coords[:-1]
        )
        for i in range(408)
    )
    layers = tuple(f"L{i}" for i in range(6))
    board = BoardGeometry(
        name="thread_safety",
        stackup=[StackupLayer(name, i, "copper", 35e-6) for i, name in enumerate(layers)],
        polygons=[CopperPolygon("GND", name, outer, holes) for name in layers],
        pads=[Pad("J1", "1", "VCC", "Multi-Layer", 10.0, 10.0, 1.4, 1.4, drill_mm=0.7)],
        vias=[
            Via("VCC", 20.0, 15.0, 0.3, 0.65, "L0", "L5"),
            Via("SIG", 25.0, 18.0, 0.25, 0.55, "L0", "L5"),
        ],
    )
    # Exceed the layer-dispatch threshold: the previous 28,800-cell fixture
    # silently took the serial fill path even with the performance budget on.
    pitch = 0.3125
    x = np.arange(pitch / 2, 40.0, pitch)
    y = np.arange(pitch / 2, 30.0, pitch)
    assert len(layers) * len(x) * len(y) >= 65536

    with performance_budget_scope(False):
        serial_fill = mesh._rasterize_board_copper_fill(board, layers, x, y, pitch, pitch)
    with performance_budget_scope(True):
        parallel_fill = mesh._rasterize_board_copper_fill(board, layers, x, y, pitch, pitch)
    np.testing.assert_allclose(parallel_fill, serial_fill, rtol=0, atol=1e-12)
    # Each layer foil must hold a distinct GEOS object even across twin planes.
    assert len({id(f.polygon) for f in parallel_fill.foils}) == len(layers)

    shared_large_plane = parallel_fill.foils[0].polygon
    assert shapely.get_num_coordinates(shared_large_plane) > 8192
    assert not shapely.is_prepared(shared_large_plane)
    with ThreadPoolExecutor(max_workers=6) as pool:
        owns = list(
            pool.map(
                lambda _: ops.rasterize_ownership(
                    [(2, shared_large_plane)], [], [], x, y, pitch, pitch
                ),
                range(12),
            )
        )
    # The caller's shared geometry must remain unprepared and identical across all workers.
    assert not shapely.is_prepared(shared_large_plane)
    for own in owns[1:]:
        np.testing.assert_array_equal(own.primary, owns[0].primary)


@pytest.mark.parametrize(
    ("is_tht", "drill", "pad_xmin", "skip_top_disk"),
    [
        (True, 0.25, -0.2, True),  # the drill must still cut the explicit land
        (True, 0.25, 0.125, True),  # exactly half the drill diameter
        (True, 0.02, 0.04, True),  # the 0.05 mm floor controls a small drill
        (True, 0.25, 0.126, False),  # just outside the match radius
        (False, 0.25, -0.2, False),  # ordinary vias never suppress their disks
    ],
)
def test_via_disk_respects_tht_polygons_per_layer(is_tht, drill, pad_xmin, skip_top_disk):
    from eprjphys.core.ir import CopperPolygon

    layers = ("top", "inner", "bottom")
    land = box(pad_xmin, -0.25, 0.875, 0.25)
    outline = tuple(land.exterior.coords[:-1])
    pad = Pad(
        "J1", "1", "V", "Multi-Layer", 0, 0, 1.0, 0.5,
        copper_polygons=tuple(CopperPolygon("V", layer, outline) for layer in layers[:2]),
    )
    # A distinct via primitive provides the drill. A matching polygon exists
    # on the inner layer too, but it must never suppress an interior annulus.
    via = Via("V", 0, 0, drill, 1.0, "bottom", "top", is_tht_pad=is_tht)
    board = BoardGeometry("per-layer THT", pads=[pad], vias=[via])
    pitch = 0.25
    axis = np.arange(-1 + pitch / 2, 1, pitch)
    fill = mesh._rasterize_board_copper_fill(board, layers, axis, axis, pitch, pitch)

    center = Point(0, 0)
    disk = center.buffer(0.5, quad_segs=16)
    hole = center.buffer(drill / 2, quad_segs=16)
    expected = (land if skip_top_disk else land.union(disk), land.union(disk), disk)
    for i, raw in enumerate(expected):
        copper = raw.difference(hole)
        assert fill.foils[i].polygon.symmetric_difference(copper).area < 1e-12
        assert fill[i].sum() * pitch**2 == pytest.approx(copper.area, abs=1e-12, rel=0)
