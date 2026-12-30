"""Unit tests for shared PCB geometry and layer-span primitives."""

from __future__ import annotations

import math

import pytest
from shapely import box

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    FootprintGraphic,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.pcb_geometry import (
    canonical_layer,
    geometry_midpoint,
    layer_side,
    ordered_copper_layers,
    pad_copper_polygon,
    pad_drill_polygon,
    pad_layers,
    placement_faces,
    trace_polygon,
    valid_polygon,
    via_copper_polygon,
    via_drill_polygon,
    via_layer_range,
    via_layers,
)
from helpers.board_builders import rect

_rect = rect


def test_layer_normalization_helpers() -> None:
    assert canonical_layer("TopLayer") == "Top Layer"
    assert canonical_layer("F.Cu") == "Top Layer"
    assert canonical_layer("L1") == "Top Layer"
    assert canonical_layer("BottomLayer") == "Bottom Layer"
    assert canonical_layer("B.Cu") == "Bottom Layer"
    assert canonical_layer("Multi-Layer") == "Multi-Layer"
    assert canonical_layer("through") == "Multi-Layer"
    assert canonical_layer("Inner1") == "Inner1"

    assert layer_side("TopLayer") == "top"
    assert layer_side("F.SilkS") == "top"
    assert layer_side("Bottom Layer") == "bottom"
    assert layer_side("B.Mask") == "bottom"
    assert layer_side("Multi-Layer") == "both"
    assert layer_side("Inner2") is None

    assert placement_faces("Top Layer") == "F"
    assert placement_faces("Bottom Layer") == "B"
    assert placement_faces("Multi-Layer") == "FB"
    assert placement_faces("*.Cu") == "FB"
    assert placement_faces("Inner1") == ""


def test_ordered_copper_layers_stackup_and_fallback() -> None:
    board = BoardGeometry(
        name="4layer",
        stackup=[
            StackupLayer("TopLayer", 0, "copper", 35e-6),
            StackupLayer("Inner1", 1, "copper", 18e-6),
            StackupLayer("Inner2", 2, "copper", 18e-6),
            StackupLayer("BottomLayer", 3, "copper", 35e-6),
        ],
    )
    assert ordered_copper_layers(board) == ["Top Layer", "Inner1", "Inner2", "Bottom Layer"]

    empty_board = BoardGeometry(name="empty")
    assert ordered_copper_layers(empty_board) == ["Top Layer", "Bottom Layer"]


def test_valid_polygon_min_area_and_self_intersection() -> None:
    assert valid_polygon(((0.0, 0.0), (1.0, 0.0))) is None

    tiny = _rect(0.0, 0.0, 1e-4, 1e-4)  # area = 1e-8
    assert valid_polygon(tiny) is not None
    assert valid_polygon(tiny, min_area=1e-6) is None

    normal = _rect(0.0, 0.0, 2.0, 2.0)
    hole = _rect(0.5, 0.5, 1.5, 1.5)
    geom = valid_polygon(normal, holes=(hole,), min_area=1e-6)
    assert geom is not None
    assert geom.area == pytest.approx(3.0)

    # Bowtie self-intersection gets repaired by buffer(0)
    bowtie = ((0.0, 0.0), (2.0, 2.0), (2.0, 0.0), (0.0, 2.0), (0.0, 0.0))
    repaired = valid_polygon(bowtie)
    assert repaired is not None
    assert repaired.is_valid


def test_pad_copper_polygon_rotation_placeholder_and_bare_npth() -> None:
    # Placeholder pad returns None by default, or geometry when allow_placeholder=True
    placeholder = Pad("U1", "1", "VCC", "Top Layer", 10.0, 5.0, 2.0, 1.0, is_placeholder=True)
    assert pad_copper_polygon(placeholder) is None
    allowed = pad_copper_polygon(placeholder, allow_placeholder=True)
    assert allowed is not None
    assert allowed.area == pytest.approx(2.0)

    # Bare NPTH returns None
    npth = Pad(
        "H1",
        "1",
        "",
        "Multi-Layer",
        5.0,
        5.0,
        3.2,
        3.2,
        drill_mm=3.2,
        plated=False,
    )
    assert pad_copper_polygon(npth) is None

    # NPTH with larger copper ring keeps copper
    npth_ring = Pad(
        "H2",
        "1",
        "GND",
        "Multi-Layer",
        5.0,
        5.0,
        4.0,
        4.0,
        drill_mm=3.2,
        plated=False,
    )
    assert pad_copper_polygon(npth_ring) is not None

    # Fallback rectangle rotation
    smd = Pad("R1", "1", "SIG", "Top Layer", 10.0, 20.0, 2.0, 1.0)
    unrotated = pad_copper_polygon(smd)
    rotated = pad_copper_polygon(smd, fallback_angle_deg=90.0)
    assert unrotated is not None and rotated is not None
    assert unrotated.bounds == pytest.approx((9.0, 19.5, 11.0, 20.5))
    assert rotated.bounds == pytest.approx((9.5, 19.0, 10.5, 21.0))

    # True copper_polygons take precedence over fallback rectangle
    poly_pad = Pad(
        "R2",
        "1",
        "SIG",
        "Top Layer",
        0.0,
        0.0,
        1.0,
        1.0,
        copper_polygons=(CopperPolygon("SIG", "Top Layer", _rect(0.0, 0.0, 3.0, 1.0)),),
    )
    poly_geom = pad_copper_polygon(poly_pad, fallback_angle_deg=90.0)
    assert poly_geom is not None
    assert poly_geom.area == pytest.approx(3.0)


def test_pad_layers_and_via_layers_multilayer_flag() -> None:
    stack = ["Top Layer", "Inner1", "Inner2", "Bottom Layer"]

    smd = Pad("R1", "1", "SIG", "TopLayer", 0.0, 0.0, 1.0, 1.0)
    assert pad_layers(smd, stack) == frozenset({"Top Layer"})
    assert pad_layers(smd, stack, include_multilayer=True) == frozenset({"Top Layer"})

    tht = Pad("J1", "1", "GND", "Multi-Layer", 0.0, 0.0, 1.5, 1.5, drill_mm=0.8)
    assert pad_layers(tht, stack) == frozenset(stack)
    assert pad_layers(tht, stack, include_multilayer=True) == frozenset(stack) | {"Multi-Layer"}

    through_via = Via("GND", 1.0, 1.0, 0.3, 0.6, "Top Layer", "Bottom Layer", hole_type="through")
    assert via_layers(through_via, stack) == frozenset(stack)
    assert via_layers(through_via, stack, include_multilayer=True) == (
        frozenset(stack) | {"Multi-Layer"}
    )

    blind_via = Via("SIG", 2.0, 2.0, 0.2, 0.4, "Top Layer", "Inner1", hole_type="blind")
    assert via_layers(blind_via, stack) == frozenset({"Top Layer", "Inner1"})
    assert via_layers(blind_via, stack, include_multilayer=True) == frozenset(
        {"Top Layer", "Inner1"}
    )

    unknown_via = Via("GND", 3.0, 3.0, 0.3, 0.6, "UnknownStart", "UnknownEnd", hole_type="blind")
    assert via_layers(unknown_via, stack) == frozenset(stack)
    assert via_layers(unknown_via, stack, include_multilayer=True) == (
        frozenset(stack) | {"Multi-Layer"}
    )


def test_via_layer_range() -> None:
    idx = {"Top Layer": 0, "Inner1": 1, "Inner2": 2, "Bottom Layer": 3}
    v_fwd = Via("SIG", 0.0, 0.0, 0.2, 0.4, "Top Layer", "Inner2")
    v_rev = Via("SIG", 0.0, 0.0, 0.2, 0.4, "Bottom Layer", "Inner1")
    v_alias = Via("SIG", 0.0, 0.0, 0.2, 0.4, "TopLayer", "BottomLayer")
    v_missing = Via("SIG", 0.0, 0.0, 0.2, 0.4, "Top Layer", "Inner99")

    assert via_layer_range(v_fwd, idx) == (0, 2)
    assert via_layer_range(v_rev, idx) == (1, 3)
    assert via_layer_range(v_alias, idx) == (0, 3)
    assert via_layer_range(v_missing, idx) is None


def test_drill_via_trace_and_midpoint_builders() -> None:
    pad = Pad("J1", "1", "GND", "Multi-Layer", 2.0, 3.0, 1.5, 1.5, drill_mm=0.8)
    drill = pad_drill_polygon(pad)
    assert drill is not None
    assert drill.area == pytest.approx(math.pi * 0.4**2, rel=0.05)

    via = Via("GND", 4.0, 5.0, 0.3, 0.6, "Top Layer", "Bottom Layer")
    assert via_copper_polygon(via) is not None
    assert via_drill_polygon(via) is not None
    assert via_copper_polygon(Via("GND", 0.0, 0.0, 0.0, 0.0, "Top Layer", "Bottom Layer")) is None
    assert via_drill_polygon(Via("GND", 0.0, 0.0, 0.0, 0.6, "Top Layer", "Bottom Layer")) is None

    trace = TraceSegment("SIG", "Top Layer", (0.0, 0.0), (5.0, 0.0), 0.2)
    tgeom = trace_polygon(trace)
    assert tgeom is not None and tgeom.area > 1.0
    assert trace_polygon(TraceSegment("SIG", "Top Layer", (0.0, 0.0), (1.0, 0.0), 0.0)) is None

    a = box(0.0, 0.0, 2.0, 2.0)
    b = box(4.0, 0.0, 6.0, 2.0)
    assert geometry_midpoint(a, b) == pytest.approx((3.0, 1.0))

    c = box(1.0, 0.0, 3.0, 2.0)
    mx, my = geometry_midpoint(a, c)
    assert 1.0 <= mx <= 2.0 and 0.0 <= my <= 2.0


def test_padcheck_2d_compatibility_reexports() -> None:
    from eprjphys.solvers import padcheck_2d

    assert padcheck_2d.canonical_layer is canonical_layer
    assert padcheck_2d.layer_side is layer_side
    assert padcheck_2d.placement_faces is placement_faces
    assert padcheck_2d.ordered_copper_layers is ordered_copper_layers
    assert padcheck_2d.pad_copper_polygon is pad_copper_polygon
    assert padcheck_2d.pad_drill_polygon is pad_drill_polygon
    assert padcheck_2d.via_copper_polygon is via_copper_polygon
    assert padcheck_2d.via_drill_polygon is via_drill_polygon
    assert padcheck_2d.trace_polygon is trace_polygon


def test_static_context_free_fallback_avoids_ambiguous_l2_bottom() -> None:
    assert canonical_layer("L2") == "L2"
    assert canonical_layer("2") == "2"
    assert canonical_layer("L4") == "L4"
    assert layer_side("L2") is None
    assert layer_side("2") is None
    assert placement_faces("L2") == ""
    assert placement_faces("2") == ""

    assert canonical_layer("TopLayer") == "Top Layer"
    assert canonical_layer("B.Cu") == "Bottom Layer"
    assert canonical_layer("Multi-Layer") == "Multi-Layer"


def test_single_and_two_layer_stackup_aware_resolution() -> None:
    board_1l = BoardGeometry(
        name="1layer",
        stackup=[StackupLayer("L1", 0, "copper", 35e-6)],
    )
    assert ordered_copper_layers(board_1l) == ["Top Layer"]
    assert canonical_layer("L1", board=board_1l) == "Top Layer"
    assert layer_side("L1", board=board_1l) == "top"
    assert placement_faces("L1", board=board_1l) == "F"

    board_2l_l = BoardGeometry(
        name="2layer_L",
        stackup=[
            StackupLayer("L1", 0, "copper", 35e-6),
            StackupLayer("L2", 1, "copper", 35e-6),
        ],
    )
    assert ordered_copper_layers(board_2l_l) == ["Top Layer", "Bottom Layer"]
    assert canonical_layer("L2", board=board_2l_l) == "Bottom Layer"
    assert layer_side("L2", board=board_2l_l) == "bottom"
    assert placement_faces("L2", board=board_2l_l) == "B"

    board_2l_num = BoardGeometry(
        name="2layer_num",
        stackup=[
            StackupLayer("1", 0, "copper", 35e-6),
            StackupLayer("2", 1, "copper", 35e-6),
        ],
    )
    assert ordered_copper_layers(board_2l_num) == ["Top Layer", "Bottom Layer"]
    assert canonical_layer("2", board=board_2l_num) == "Bottom Layer"
    assert layer_side("2", board=board_2l_num) == "bottom"
    assert placement_faces("2", board=board_2l_num) == "B"


def test_four_layer_mixed_naming_no_false_short_and_blind_via() -> None:
    from eprjphys.solvers.copper_dfm import run_copper_dfm
    from eprjphys.solvers.padcheck_2d import run_padcheck

    blind_via = Via("GND", 5.0, 5.0, 0.2, 0.4, "Top Layer", "L2", hole_type="blind")
    board = BoardGeometry(
        name="4layer_mixed",
        outline=BoardOutline(exterior_mm=_rect(0.0, 0.0, 20.0, 20.0)),
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6),
            StackupLayer("L2", 1, "copper", 18e-6),
            StackupLayer("L3", 2, "copper", 18e-6),
            StackupLayer("Bottom Layer", 3, "copper", 35e-6),
        ],
        traces=[
            TraceSegment("GND", "L2", (2.0, 10.0), (18.0, 10.0), 0.3),
            TraceSegment("SIG_A", "Bottom Layer", (2.0, 10.0), (18.0, 10.0), 0.3),
        ],
        vias=[blind_via],
    )

    layers = ordered_copper_layers(board)
    assert layers == ["Top Layer", "L2", "L3", "Bottom Layer"]
    assert via_layers(blind_via, layers, board=board) == frozenset({"Top Layer", "L2"})

    dfm_report = run_copper_dfm(board)
    assert not any(f["code"] == "D001" for f in dfm_report["findings"])

    padcheck_report = run_padcheck(board)
    assert not any(f["code"] == "TRACK_CLEAR" for f in padcheck_report["findings"])


def test_multilayer_numeric_and_custom_stackup_bottom_components() -> None:
    from eprjphys.solvers.board_space import BoardSpace
    from eprjphys.solvers.copper_dfm import run_copper_dfm
    from eprjphys.solvers.layout_repairs import _envelopes
    from eprjphys.solvers.padcheck_2d import run_padcheck
    from eprjphys.solvers.placement_scene import NeighborhoodIndex

    board_4l = BoardGeometry(
        name="4layer_numeric",
        outline=BoardOutline(exterior_mm=_rect(0.0, 0.0, 20.0, 20.0)),
        stackup=[
            StackupLayer("L1", 0, "copper", 35e-6),
            StackupLayer("L2", 1, "copper", 18e-6),
            StackupLayer("L3", 2, "copper", 18e-6),
            StackupLayer("L4", 3, "copper", 35e-6),
        ],
        components=[
            Component(
                refdes="R1",
                component_id="comp_r1",
                layer="L4",
                x_mm=10.0,
                y_mm=10.0,
                footprint="0603",
                value="10k",
                footprint_graphics=(
                    FootprintGraphic(
                        layer="Component Shape",
                        paths_mm=(_rect(9.0, 9.0, 11.0, 11.0),),
                        width_mm=0.1,
                        filled=True,
                    ),
                ),
            ),
            Component(
                refdes="R2",
                component_id="comp_r2",
                layer="L4",
                x_mm=10.5,
                y_mm=10.0,
                footprint="0603",
                value="10k",
                footprint_graphics=(
                    FootprintGraphic(
                        layer="Component Shape",
                        paths_mm=(_rect(9.5, 9.0, 11.5, 11.0),),
                        width_mm=0.1,
                        filled=True,
                    ),
                ),
            ),
            Component(
                refdes="R3",
                component_id="comp_r3",
                layer="L1",
                x_mm=10.0,
                y_mm=10.0,
                footprint="0603",
                value="10k",
                footprint_graphics=(
                    FootprintGraphic(
                        layer="Component Shape",
                        paths_mm=(_rect(9.0, 9.0, 11.0, 11.0),),
                        width_mm=0.1,
                        filled=True,
                    ),
                ),
            ),
        ],
        pads=[
            Pad("R1", "1", "NET1", "L4", 9.5, 10.0, 0.8, 0.8),
            Pad("R1", "2", "NET2", "L4", 10.5, 10.0, 0.8, 0.8),
            Pad("R2", "1", "NET3", "L4", 10.0, 10.0, 0.8, 0.8),
            Pad("R2", "2", "NET4", "L4", 11.0, 10.0, 0.8, 0.8),
            Pad("R3", "1", "NET5", "L1", 9.5, 10.0, 0.8, 0.8),
            Pad("R3", "2", "NET6", "L1", 10.5, 10.0, 0.8, 0.8),
        ],
    )

    assert ordered_copper_layers(board_4l) == ["Top Layer", "L2", "L3", "Bottom Layer"]
    assert canonical_layer("L4", board=board_4l) == "Bottom Layer"
    assert layer_side("L4", board=board_4l) == "bottom"
    assert placement_faces("L4", board=board_4l) == "B"
    assert layer_side("L2", board=board_4l) is None
    assert placement_faces("L2", board=board_4l) == ""

    # 6-layer numeric naming
    board_6l = BoardGeometry(
        name="6layer_numeric",
        stackup=[StackupLayer(f"L{i}", i - 1, "copper", 35e-6) for i in range(1, 7)],
    )
    assert ordered_copper_layers(board_6l) == [
        "Top Layer",
        "L2",
        "L3",
        "L4",
        "L5",
        "Bottom Layer",
    ]
    assert layer_side("L6", board=board_6l) == "bottom"
    assert placement_faces("L6", board=board_6l) == "B"
    assert layer_side("L4", board=board_6l) is None

    # Custom layer names resolved consistently
    board_custom = BoardGeometry(
        name="4layer_custom",
        stackup=[
            StackupLayer("Top_Cu", 0, "copper", 35e-6),
            StackupLayer("GND_L2", 1, "copper", 18e-6),
            StackupLayer("PWR_L3", 2, "copper", 18e-6),
            StackupLayer("Bot_Cu", 3, "copper", 35e-6),
        ],
    )
    assert ordered_copper_layers(board_custom) == [
        "Top Layer",
        "GND_L2",
        "PWR_L3",
        "Bottom Layer",
    ]
    assert canonical_layer("Bot_Cu", board=board_custom) == "Bottom Layer"
    assert canonical_layer("gnd_l2", board=board_custom) == "GND_L2"
    assert layer_side("Bot_Cu", board=board_custom) == "bottom"
    assert placement_faces("Bot_Cu", board=board_custom) == "B"

    # Downstream solvers classify L4 components on Bottom Layer and detect overlap
    index = NeighborhoodIndex(board_4l)
    space = BoardSpace(index).measure(None, "Bottom Layer", offset=0, limit=10, full=False)
    assert space["unknown_face_count"] == 0
    assert space["rows"][0][0] == "Bottom Layer"
    assert space["rows"][0][1] == 2

    state, _ = index.observe(["R1", "R2", "R3"], {}, radius=2.0, clearance=0.2, limit=10)
    assert state["hull_overlaps"] == 1
    assert state["overlap_pairs"] == [["R1", "R2"]]

    env, _ = _envelopes(board_4l, {})
    assert "B" in env["R1"] and "B" in env["R2"] and "F" in env["R3"]

    dfm_report = run_copper_dfm(board_4l)
    d013 = [f for f in dfm_report["findings"] if f["code"] == "D013"]
    assert len(d013) == 1
    assert set(d013[0]["refdes"]) == {"R1", "R2"}
    assert d013[0]["layer"] == "Bottom Layer"

    padcheck_report = run_padcheck(board_4l)
    body_findings = [f for f in padcheck_report["findings"] if f["code"] == "BODY"]
    assert body_findings
    assert all("R3" not in f["refdes"] for f in body_findings)
    assert all(f["layer"] == "Bottom Layer" for f in body_findings)


def test_ordered_copper_layers_no_stackup_natural_order() -> None:
    board = BoardGeometry(
        name="no_stackup",
        traces=[
            TraceSegment("N1", "Bottom Layer", (0.0, 0.0), (1.0, 0.0), 0.2),
            TraceSegment("N2", "L10", (0.0, 1.0), (1.0, 1.0), 0.2),
            TraceSegment("N3", "L2", (0.0, 2.0), (1.0, 2.0), 0.2),
            TraceSegment("N4", "L3", (0.0, 3.0), (1.0, 3.0), 0.2),
            TraceSegment("N5", "Top Layer", (0.0, 4.0), (1.0, 4.0), 0.2),
        ],
    )
    assert ordered_copper_layers(board) == ["Top Layer", "L2", "L3", "L10", "Bottom Layer"]
