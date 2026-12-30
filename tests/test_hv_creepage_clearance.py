"""Tests for IPC-2221B / IEC 60664-1 PCB clearance and slot-aware creepage screening."""

from __future__ import annotations

import math

import pytest
from shapely.geometry import Polygon

from eprjphys.adapters import load_board
from eprjphys.demo import demo_board_path
from eprjphys.solvers.hv_creepage_clearance import (
    board_hv_spacing_audit,
    iec60664_altitude_factor,
    iec60664_min_creepage_mm,
    ipc2221b_min_spacing_mm,
    measure_pair_clearance_and_creepage,
)


def test_ipc2221b_table_and_linear_extension() -> None:
    assert ipc2221b_min_spacing_mm(15.0, conductor_class="external_coated") == 0.05
    assert ipc2221b_min_spacing_mm(100.0, conductor_class="external_uncoated") == 0.60
    assert ipc2221b_min_spacing_mm(300.0, conductor_class="internal") == 0.20
    assert ipc2221b_min_spacing_mm(500.0, conductor_class="external_uncoated") == 2.50
    assert math.isclose(
        ipc2221b_min_spacing_mm(1000.0, conductor_class="external_uncoated"),
        2.50 + 500.0 * 0.005,
        rel_tol=1.0e-12,
    )
    assert (
        ipc2221b_min_spacing_mm(300.0, conductor_class="external_uncoated")
        > ipc2221b_min_spacing_mm(300.0, conductor_class="external_coated")
        > ipc2221b_min_spacing_mm(300.0, conductor_class="internal")
    )


def test_iec60664_altitude_and_creepage_monotonicity() -> None:
    assert iec60664_altitude_factor(0.0) == 1.0
    assert iec60664_altitude_factor(2000.0) == 1.0
    assert math.isclose(iec60664_altitude_factor(3000.0), 1.14, abs_tol=1.0e-12)
    assert math.isclose(iec60664_altitude_factor(5000.0), 1.48, abs_tol=1.0e-12)

    c_pd1 = iec60664_min_creepage_mm(250.0, pollution_degree=1, material_group="IIIa")
    c_pd2 = iec60664_min_creepage_mm(250.0, pollution_degree=2, material_group="IIIa")
    c_pd3 = iec60664_min_creepage_mm(250.0, pollution_degree=3, material_group="IIIa")
    assert c_pd1 < c_pd2 < c_pd3

    c_g1 = iec60664_min_creepage_mm(250.0, pollution_degree=2, material_group="I")
    c_g2 = iec60664_min_creepage_mm(250.0, pollution_degree=2, material_group="II")
    c_g3 = iec60664_min_creepage_mm(250.0, pollution_degree=2, material_group="IIIa")
    assert c_g1 < c_g2 < c_g3

    c_reinf = iec60664_min_creepage_mm(
        250.0, pollution_degree=2, material_group="IIIa", insulation="reinforced"
    )
    assert math.isclose(c_reinf, 2.0 * c_g3, rel_tol=1.0e-12)


def test_milled_slot_extends_creepage_without_changing_clearance() -> None:
    geom_a = Polygon([(0.0, 0.0), (2.0, 0.0), (2.0, 10.0), (0.0, 10.0)])
    geom_b = Polygon([(4.0, 0.0), (6.0, 0.0), (6.0, 10.0), (4.0, 10.0)])
    # 1.5 mm wide milled isolation slot extending past both ends of the conductors
    slot = Polygon([(2.25, -2.0), (3.75, -2.0), (3.75, 12.0), (2.25, 12.0)])

    no_slot = measure_pair_clearance_and_creepage(geom_a, geom_b)
    with_slot = measure_pair_clearance_and_creepage(geom_a, geom_b, cutouts_mm=[slot])
    assert math.isclose(no_slot["clearance_mm"], 2.0, abs_tol=1.0e-9)
    assert math.isclose(no_slot["creepage_mm"], 2.0, abs_tol=1.0e-9)
    assert no_slot["slot_extended_creepage"] is False

    assert math.isclose(with_slot["clearance_mm"], 2.0, abs_tol=1.0e-9)
    assert with_slot["creepage_mm"] > 5.0
    assert with_slot["slot_extended_creepage"] is True


def test_board_hv_spacing_audit_real_demo_board() -> None:
    board = load_board(demo_board_path())
    low_v = board_hv_spacing_audit(board, {"+5V": 5.0, "GND": 0.0}, standard="ipc2221b")
    assert low_v["check_count"] >= 1
    assert low_v["confidence_level"] == "screen_only"
    assert low_v["passed"] is True

    hv = board_hv_spacing_audit(
        board, {"+5V": 400.0, "GND": 0.0}, standard="iec60664", insulation="reinforced"
    )
    assert hv["violation_count"] >= 1
    assert hv["passed"] is False
    assert hv["violations"][0]["point_a_mm"] != hv["violations"][0]["point_b_mm"]


def test_hv_validation_guards() -> None:
    with pytest.raises(ValueError):
        ipc2221b_min_spacing_mm(-10.0)
    with pytest.raises(ValueError):
        iec60664_altitude_factor(6000.0)
    with pytest.raises(ValueError):
        iec60664_min_creepage_mm(100.0, pollution_degree=4)  # type: ignore[arg-type]
