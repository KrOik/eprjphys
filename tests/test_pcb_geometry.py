"""Unit tests for shared PCB geometry and layer-span primitives."""

from __future__ import annotations

import math

import pytest
from shapely import box

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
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


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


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
