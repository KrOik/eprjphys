"""Saved board outlines and per-face occupancy are geometric measurements only."""

from __future__ import annotations

from copy import deepcopy

import pytest

from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, KeepoutRegion, Pad
from eprjphys.solvers.board_index import BoardIndex
from eprjphys.solvers.placement_scene import NeighborhoodIndex

TOP = "Top Layer"
BOTTOM = "Bottom Layer"


def box(x, y, w, h):
    return ((x, y), (x + w, y), (x + w, y + h), (x, y + h))


def fixture():
    board = BoardGeometry("window")
    outer = box(0, 0, 10, 8)
    board.outline = BoardOutline((*outer, outer[0]), (box(5, 5, 2, 2),))
    board.keepouts = [
        KeepoutRegion(TOP, box(2, 1, 1.5, 1)),
        KeepoutRegion(TOP, box(3, 1, 1, 1)),
    ]
    for ref, side, x in (("A1", TOP, 1.4), ("A2", TOP, 3), ("B1", BOTTOM, 4)):
        board.components.append(Component(ref, ref, side, x, 2))
        board.pads.append(Pad(ref, "1", "VDD", side, x, 2, 2, 2))
    return board


def test_outline_ring_order_closed_exactly_once_across_pages():
    board = fixture()
    q = BoardIndex(NeighborhoodIndex(board)).query
    rows = []
    offset = 0
    while offset is not None:
        result = q(view="outline", page_size=3, offset=offset)
        rows.extend(result["rows"])
        offset = result["page"]["next_offset"]
    assert result["outline"]["area_mm2"] == 76
    assert [r[0] for r in rows] == [0] * 4 + [1] * 4
    assert rows[3][4:] == rows[0][2:4]
    assert rows[7][4:] == rows[4][2:4]
    result["outline"]["bounds_mm"][0] = 123
    assert q(view="space")["outline"]["bounds_mm"] == [0, 0, 10, 8]


def test_partial_hulls_by_face_do_not_double_count_or_require_anchor_inside():
    board = fixture()
    original = deepcopy(board)
    q = BoardIndex(NeighborhoodIndex(board)).query
    bounds = [2, 1, 4, 3]
    assert [r[0] for r in q(view="catalog", bbox_mm=bounds)["rows"]] == ["A2"]
    space = q(view="space", bbox_mm=bounds)
    assert space["region"]["area_mm2"] == 4
    assert space["rows"] == [
        [TOP, 2, 4.0, 0.8, 100.0, 2, 2.0],
        [BOTTOM, 1, 2.0, 0.0, 50.0, 0, 0.0],
    ]
    assert q(view="space", bbox_mm=bounds, layer=BOTTOM)["rows"] == [space["rows"][1]]
    assert q(view="space", bbox_mm=[4, 4, 8, 8])["region"]["area_mm2"] == 12
    outside = q(view="space", bbox_mm=[5, 5, 7, 7])
    assert outside["region"]["area_mm2"] == 0 and outside["rows"][0][4] is None
    assert board == original


def test_space_missing_or_invalid_outline_and_unsupported_filters():
    board = fixture()
    for status, outline in [
        ("missing", None),
        ("invalid", BoardOutline(((0, 0), (2, 0), (0, 2), (2, 2)))),
    ]:
        board.outline = outline
        q = BoardIndex(NeighborhoodIndex(board)).query
        assert q(view="outline")["outline"]["status"] == status
        with pytest.raises(ValueError, match="valid outline"):
            q(view="space")
        explicit = q(view="space", bbox_mm=[0, 0, 2, 3])
        assert explicit["region"]["scope"] == "unclipped_window"
        assert explicit["region"]["area_mm2"] == 6
    for options in [
        dict(view="space", layer="Inner Layer 1"),
        dict(view="outline", refs=["A1"]),
        dict(view="space", nets=["VDD"]),
        dict(view="outline", bbox_mm=[0, 0, 2, 2]),
    ]:
        with pytest.raises(ValueError):
            q(**options)
