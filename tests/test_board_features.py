"""Saved feature queries use actual XY intersections and stable source indices."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    KeepoutRegion,
    Pad,
    TraceSegment,
    Via,
)
from eprjphys.solvers.board_index import BoardIndex
from eprjphys.solvers.pad_probes import PadIndex
from eprjphys.solvers.placement_scene import NeighborhoodIndex

TOP = "Top Layer"
BOTTOM = "Bottom Layer"
WINDOW = [2, 2, 4, 4]


def _box(x, y, w, h):
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def _board():
    b = BoardGeometry("window")
    b.components = [
        Component("J1", "A", TOP, 1.5, 3),
        Component("H1", "B", BOTTOM, 3.7, 3),
        Component("P1", "C", TOP, 3, 2.4),
    ]
    b.pads = [
        Pad("J1", "1", "VBUS", TOP, 1.5, 3, 2, 1),
        Pad("H1", "1", "", BOTTOM, 3.7, 3, 0.4, 0.4, drill_mm=0.4, plated=False),
        Pad("P1", "1", "GND", TOP, 3, 2.4, 0.6, 0.6, drill_mm=0.3),
        Pad("P1", "2", "GND", TOP, 3, 2.4, 0.3, 0.3, is_placeholder=True),
    ]
    b.traces = [
        # The diagonal's box overlaps the window but its copper does not.
        TraceSegment("OUT", TOP, (0, 3), (3, 0), 0.11),
        TraceSegment("VDD", TOP, (-2.123456789, 3), (7, 3), 0.2),
        TraceSegment("GND", BOTTOM, (0, 4.125), (6, 4.125), 0.25),
        TraceSegment("invalid", TOP, (2, 2), (4, 4), 0),
    ]
    b.vias = [
        Via("GND", 3, 2.4, 0.3, 0.6, TOP, BOTTOM, is_tht_pad=True),
        Via("VDD", 3, 3, 0.2, 0.45, TOP, BOTTOM),
        Via("OUT", 4.15, 4.15, 0.15, 0.4, TOP, BOTTOM),
    ]
    b.polygons = [
        CopperPolygon("OUT", TOP, _box(0, 0, 8, 8), (_box(1, 1, 5, 5),)),
        CopperPolygon("VDD", BOTTOM, _box(1, 1, 2, 2)),
    ]
    b.keepouts = [KeepoutRegion(TOP, _box(2, 2, 0.5, 0.5), prohibit_types=("via",))]
    return b


@pytest.mark.parametrize("factory", [PadIndex, NeighborhoodIndex])
def test_window_includes_crossing_envelopes_and_tangencies_but_excludes_voids(factory):
    b = _board()
    original = deepcopy(b)
    idx = BoardIndex(factory(b))
    result = idx.query(view="features", bbox_mm=WINDOW)
    assert result["feature_counts"] == dict(hull=3, keepout=1, pad=3, via=1, track=2, fill=1)
    assert result["omitted_board_features"] == {"track": 1}
    assert result["summary"]["excluded_pad_records"] == 1
    assert result["page"]["total"] == 11
    rows = {(r[0], r[1]): r[2:] for r in result["rows"]}
    assert ("hull", 0) in rows and ("track", 0) not in rows and ("fill", 0) not in rows
    assert ("via", 1) in rows and ("via", 2) not in rows and ("via", 0) not in rows
    assert rows["track", 2][0:2] == ["GND", [BOTTOM]]
    assert rows["pad", 1][-1] is False
    assert rows["pad", 2][-1] is True
    assert rows["pad", 0][2] == [0.5, 2.5, 2.5, 3.5]
    assert b == original


def test_feature_filters_are_intersections_and_full_restores_coordinates():
    q = BoardIndex(NeighborhoodIndex(_board())).query

    def select(*cols, **filters):
        return q(view="features", bbox_mm=WINDOW, columns=list(cols), **filters)["rows"]

    assert select("kind", "index", nets=["VDD"], layer="top") == [["via", 1], ["track", 1]]
    assert select("kind", "index", refs=["J1"]) == [["hull", 0], ["pad", 0]]
    assert select("pad", layer="bottom", kinds=["pad"], search="p1.") == [["P1.1"]]
    assert select("index", "drill_mm", "pad_mm", kinds=["via"]) == [[1, 0.2, 0.45]]
    args = dict(kinds=["track"], nets=["VDD"])
    assert select("start_mm", "end_mm", "width_mm", **args) == [[[-2.123457, 3], [7, 3], 0.2]]
    assert select("start_mm", full=True, **args) == [[[-2.123456789, 3]]]
    assert select("kind", nets=["OUT"]) == []
    saved = select("prohibit_types", kinds=["keepout"])
    saved[0][0][0] = "changed"
    assert select("prohibit_types", kinds=["keepout"]) == [[["via"]]]


def test_positions_reused_across_pages_and_projections_without_cross_window_leak(monkeypatch):
    directory = BoardIndex(NeighborhoodIndex(_board()))
    features = directory.features
    lookups = []
    original = features._select

    def count(*args):
        lookups.append(args[0])
        return original(*args)

    monkeypatch.setattr(features, "_select", count)
    args = dict(view="features", bbox_mm=WINDOW)
    full = directory.query(**args)
    for i in reversed(range(full["page"]["total"])):
        row = directory.query(**args, offset=i, page_size=1, columns=["kind", "index"])
        assert row["rows"] == [full["rows"][i][:2]]
    assert len(lookups) == 1

    def n(i):
        bounds = WINDOW if i % 2 else [100, 100, 101, 101]
        return directory.query(view="features", bbox_mm=bounds)["page"]["total"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(n, range(24))) == [0, 11] * 12


def test_window_and_feature_validation():
    q = BoardIndex(NeighborhoodIndex(_board())).query
    for filters in [
        dict(view="catalog", kinds=["pad"]),
        dict(view="features"),
        dict(view="features", bbox_mm=WINDOW, kinds=["track", "track"]),
        dict(view="features", bbox_mm=WINDOW, kinds=[]),
        dict(view="features", bbox_mm=WINDOW, kinds=["hole"]),
        dict(view="features", bbox_mm=WINDOW, layer="Typo Layer"),
        dict(view="space", bbox_mm=WINDOW, include_feature_counts=1),
        dict(view="space", include_feature_counts=True),
        dict(view="features", bbox_mm=WINDOW, include_feature_counts=True),
        dict(view="features", bbox_mm=WINDOW, columns=["no_column"]),
    ]:
        with pytest.raises(ValueError):
            q(**filters)


def test_counts_share_selection_but_coverage_excludes_zero_area_and_off_board(monkeypatch):
    from eprjphys.core.ir import BoardOutline

    board = _board()
    board.outline = BoardOutline(_box(0, 0, 3, 10))
    directory = BoardIndex(NeighborhoodIndex(board))
    q = directory.query
    space = q(view="space", bbox_mm=WINDOW)
    assert "feature_counts" not in space
    combined = q(view="space", bbox_mm=WINDOW, include_feature_counts=True)
    assert combined["feature_scope"] == "closed_bbox_xy"
    assert combined["region"]["area_mm2"] == 2
    assert combined["rows"] == space["rows"]
    assert combined["rows"][1][1] == 0  # H1 is outside the outline.
    assert combined["feature_counts"]["hull"] == 3

    def unexpected(*_args):
        pytest.fail("Unfiltered details can reuse the same window selection.")

    with monkeypatch.context() as m:
        m.setattr(directory.features, "_select", unexpected)
        details = q(view="features", bbox_mm=WINDOW)
        assert details["feature_counts"] == combined["feature_counts"]
    for layer in (TOP, BOTTOM):
        simple = q(view="features", bbox_mm=WINDOW, layer=layer)
        same = q(view="space", bbox_mm=WINDOW, layer=layer, include_feature_counts=True)
        assert len(same["rows"]) == 1 and same["rows"][0][0] == layer
        assert simple["feature_counts"] == same["feature_counts"]


def test_label_projection_skips_rebuilding_copper_inside_window(monkeypatch):
    directory = BoardIndex(NeighborhoodIndex(_board()))
    scene = directory.features.scene
    args = dict(view="features", bbox_mm=[-3, -3, 10, 10])
    original = directory.query(**args)["rows"]
    directory.query(view="features", bbox_mm=WINDOW)

    def unexpected(*_args):
        pytest.fail("All line centers are inside and the query requested no geometry.")

    monkeypatch.setattr(scene, "line_at", unexpected)
    keys = directory.query(**args, columns=["index", "net", "kind"])
    assert keys["rows"] == [[i, name, kind] for kind, i, name, *_ in original]


def test_oversized_feature_arrays_can_be_retrieved_in_full():
    b = _board()
    raw = "规则" * 3100
    b.keepouts = [KeepoutRegion(TOP, _box(2, 2, 1, 1), prohibit_types=(raw, "pad"))]
    q = BoardIndex(NeighborhoodIndex(b)).query
    args = dict(view="features", bbox_mm=WINDOW, kinds=["keepout"], columns=["prohibit_types"])
    result = q(**args)
    assert result["page"]["clipped_text"]
    assert len(json.dumps(result, ensure_ascii=False).encode()) < 4096
    assert q(**args, full=True)["rows"] == [[[raw, "pad"]]]
