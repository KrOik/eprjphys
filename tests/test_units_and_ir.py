"""Unit tests for physical unit conversions and neutral BoardGeometry IR."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
from eprjphys.core.units import epcb2_units_to_mm, mil_to_mm, mm_to_m, oz_to_m


def test_unit_conversions() -> None:
    assert math.isclose(mm_to_m(25.4), 0.0254, rel_tol=1e-12)
    assert math.isclose(mil_to_mm(100.0), 2.54, rel_tol=1e-12)
    assert math.isclose(epcb2_units_to_mm(10.0), 2.54, rel_tol=1e-12)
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
