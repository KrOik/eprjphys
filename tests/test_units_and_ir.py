"""Unit tests for physical unit conversions and neutral BoardGeometry IR."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import (
    epcb2_poured_units_to_mm,
    epcb2_units_to_mm,
    mil_to_mm,
    mm_to_m,
    oz_to_m,
)


def test_unit_conversions() -> None:
    assert math.isclose(mm_to_m(25.4), 0.0254, rel_tol=1e-12)
    assert math.isclose(mil_to_mm(100.0), 2.54, rel_tol=1e-12)
    assert math.isclose(epcb2_units_to_mm(1.0), 0.0254, rel_tol=1e-12)
    assert math.isclose(epcb2_units_to_mm(100.0), 2.54, rel_tol=1e-12)
    assert math.isclose(epcb2_poured_units_to_mm(10.0), 2.54, rel_tol=1e-12)
    assert math.isclose(oz_to_m(1.0), 34.798e-6, rel_tol=1e-12)
    assert math.isclose(oz_to_m(2.0), 69.596e-6, rel_tol=1e-12)

    with pytest.raises(ValueError):
        oz_to_m(0.0)


def test_board_geometry_queries() -> None:
    board = BoardGeometry(
        name="demo_4layer",
        stackup=[
            StackupLayer(name="Top", index=1, kind="copper", thickness_m=oz_to_m(1.0)),
            StackupLayer(
                name="Core1", index=2, kind="dielectric", thickness_m=0.2e-3, material="FR4"
            ),
            StackupLayer(name="Inner1_GND", index=3, kind="copper", thickness_m=oz_to_m(0.5)),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="VCC_3V3", layer="Top", start_mm=(0.0, 0.0), end_mm=(20.0, 0.0), width_mm=1.0
            ),
            TraceSegment(
                net="USB_DP", layer="Top", start_mm=(0.0, 5.0), end_mm=(20.0, 5.0), width_mm=0.2
            ),
        ],
    )

    assert [layer.name for layer in board.copper_layers()] == ["Top", "Inner1_GND"]
    assert len(board.traces_on_net("VCC_3V3")) == 1
    assert len(board.polygons_on_layer("Inner1_GND", net="GND")) == 1
    assert len(board.polygons_on_layer("Inner1_GND", net="VCC_3V3")) == 0


def test_board_geometry_extended_helpers() -> None:
    board = BoardGeometry(
        name="extended_board",
        stackup=[
            StackupLayer(
                name="Bottom", index=3, kind="copper", thickness_m=oz_to_m(1.0), layer_id=2
            ),
            StackupLayer(name="Top", index=1, kind="copper", thickness_m=oz_to_m(1.0), layer_id=1),
            StackupLayer(
                name="Core", index=2, kind="dielectric", thickness_m=1.2e-3, material="FR4"
            ),
        ],
        pads=[
            Pad("U1", "1", "VCC_3V3", "Top", 10.0, 5.0, 0.8, 0.8),
            Pad("C1", "1", "VCC_3V3", "Top", 12.0, 5.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "Top", 13.0, 5.0, 0.6, 0.6),
            Pad("U1", "2", "GND", "Top", 10.0, 6.0, 0.8, 0.8),
        ],
        vias=[Via("GND", 13.0, 5.5, 0.2, 0.35, "Top", "Bottom")],
        components=[Component("U1", "e1", "Top", 10.0, 5.5, footprint="fp1")],
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 25.0), (0.0, 25.0))),
        pours=[PourRegion("p1", "GND", "Bottom", ((0.0, 0.0), (40.0, 0.0), (40.0, 25.0)))],
        layer_id_to_name={1: "Top", 2: "Bottom"},
    )

    assert [layer.name for layer in board.ordered_stackup()] == ["Top", "Core", "Bottom"]
    assert [layer.name for layer in board.copper_layers()] == ["Top", "Bottom"]
    assert board.net_to_refs() == {"GND": ["C1", "U1"], "VCC_3V3": ["C1", "U1"]}
    assert board.bounding_box_mm() == (0.0, 0.0, 40.0, 25.0)
    assert board.resolve_layer_name(2) == "Bottom"
    assert board.layer_name_to_id()["Top"] == 1
    assert len(board.vias_on_net("GND")) == 1
    assert len(board.pads_on_net("VCC_3V3")) == 2
