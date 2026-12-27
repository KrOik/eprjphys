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
    select = mesh._foil_window_operands

    def counted(g, windows, ids):
        result = select(g, windows, ids)
        if isinstance(result[0], np.ndarray):
            seen.append(len(result[0]))
        return result

    monkeypatch.setattr(mesh, "_foil_window_operands", counted)
    fast = mesh._foil_graph(foil, area, x, y, 1, 1)
    assert seen and len(fast.secondary_cells) >= 8
    monkeypatch.setattr(mesh, "_foil_window_operands", lambda g, w, ids: (g, w, ids))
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
