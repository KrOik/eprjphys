"""Unit tests for high-speed trace reference-plane split & return-path pre-check."""

from __future__ import annotations

import math

import pytest

from eprjphys.solvers.return_path import check_trace_return_path


def test_continuous_ground_plane_passes() -> None:
    ref_plane = [(0.0, 0.0), (50.0, 0.0), (50.0, 20.0), (0.0, 20.0)]
    trace = [(5.0, 10.0), (45.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[ref_plane],
        net_name="MIPI_CLK_P",
    )

    assert res.passed is True
    assert res.crossings == []
    assert math.isclose(res.coverage_ratio, 1.0, abs_tol=1e-9)


def test_split_reference_plane_detects_exact_crossing() -> None:
    left_plane = [(0.0, 0.0), (18.0, 0.0), (18.0, 20.0), (0.0, 20.0)]
    right_plane = [(22.0, 0.0), (50.0, 0.0), (50.0, 20.0), (22.0, 20.0)]
    trace = [(5.0, 10.0), (45.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[left_plane, right_plane],
        net_name="USB3_TX_P",
    )

    assert res.passed is False
    assert len(res.crossings) == 1
    assert math.isclose(res.uncovered_length_mm, 4.0, abs_tol=1e-6)
    assert math.isclose(res.crossings[0].suggested_stitching_via_mm[0], 20.0, abs_tol=1e-6)
    assert math.isclose(res.coverage_ratio, 0.9, abs_tol=1e-6)


def test_antipad_cutout_crossing_detected() -> None:
    full_plane = [(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)]
    antipad_void = [(15.0, 8.0), (20.0, 8.0), (20.0, 12.0), (15.0, 12.0)]
    trace = [(0.0, 10.0), (40.0, 10.0)]

    res = check_trace_return_path(
        trace_coords_mm=trace,
        ref_polygons_mm=[full_plane],
        ref_cutouts_mm=[antipad_void],
        net_name="DDR_DQS0",
    )

    assert res.passed is False
    assert len(res.crossings) == 1
    assert math.isclose(res.uncovered_length_mm, 5.0, abs_tol=1e-6)


def test_nearby_antipad_crossings_merge_on_same_trace() -> None:
    from eprjphys.core.ir import (
        BoardGeometry,
        CopperPolygon,
        NetInfo,
        StackupLayer,
        TraceSegment,
    )
    from eprjphys.report.rule_catalog import RuleThresholds
    from eprjphys.report.summary import describe_return_path
    from eprjphys.solvers.return_geometry import scan_return_geometry

    # Two adjacent via antipad voids (1.0 mm apart) crossed by two contiguous trace segments
    # on USB_P should merge into a single crossing by default (merge_radius_mm=3.0).
    hole1 = [(10.0, 9.5), (10.6, 9.5), (10.6, 10.5), (10.0, 10.5)]
    hole2 = [(11.6, 9.5), (12.2, 9.5), (12.2, 10.5), (11.6, 10.5)]
    far_hole = [(30.0, 9.5), (30.6, 9.5), (30.6, 10.5), (30.0, 10.5)]
    board = BoardGeometry(
        name="merge_test",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="Inner1_GND", index=1, kind="copper", thickness_m=35e-6),
        ],
        nets={
            "USB_P": NetInfo(name="USB_P", is_high_speed=True),
            "GND": NetInfo(name="GND", is_ground=True),
        },
        traces=[
            TraceSegment(
                net="USB_P",
                layer="TopLayer",
                start_mm=(5.0, 10.0),
                end_mm=(11.1, 10.0),
                width_mm=0.2,
            ),
            TraceSegment(
                net="USB_P",
                layer="TopLayer",
                start_mm=(11.1, 10.0),
                end_mm=(35.0, 10.0),
                width_mm=0.2,
            ),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="Inner1_GND",
                exterior_mm=[(0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)],
                holes_mm=[hole1, hole2, far_hole],
            )
        ],
    )

    merged_rep = scan_return_geometry(board, ["USB_P"], merge_radius_mm=3.0)
    assert len(merged_rep.crossings) == 2
    counts = sorted(c.merged_count for c in merged_rep.crossings)
    assert counts == [1, 2]

    unmerged_rep = scan_return_geometry(board, ["USB_P"], merge_radius_mm=0.0)
    assert len(unmerged_rep.crossings) == 3

    th = RuleThresholds.from_overrides(
        {"returnPathMergeRadiusMm": 4.5, "hotspotMergeRadiusMm": 8.0}
    )
    assert math.isclose(th.return_path_merge_radius_mm, 4.5)
    assert math.isclose(th.hotspot_merge_radius_mm, 8.0)

    desc = describe_return_path(
        net="USB_P",
        layer="TopLayer",
        ref_layer="Inner1_GND",
        kind="antipad_void",
        length_mm=1.2,
        severity_score=1.5,
        stitching_net="GND",
        merged_count=3,
    )
    assert "已合并同线邻近 3 处" in desc["explanation"]
    assert "已合并同线邻近 3 处" in desc["measured_text"]


def test_usb_control_does_not_override_explicit_high_speed_or_data_lanes():
    from eprjphys.core.net_classification import classify_high_speed_net_name as fast

    for name in ("USB_RENUMN", "USB_RE_ENUM", "USB1_ENUM_N"):
        assert not fast(name)
        assert fast(name, marked=True)
    for name in ("USB_N", "USB_P", "USB_DP", "USB_DM", "USB3_TX_N", "USB_CLK"):
        assert fast(name)


@pytest.mark.parametrize("indexed", [False, True])
def test_via_escape_requires_connected_local_gap_with_reference_recovery(indexed):
    from dataclasses import replace

    from eprjphys.core.ir import (
        BoardGeometry,
        CopperPolygon,
        NetInfo,
        StackupLayer,
        TraceSegment,
        Via,
    )
    from eprjphys.solvers.return_geometry import ReturnPathIssueKind, scan_return_geometry

    def box(left, right):
        return ((left, 4.6), (right, 4.6), (right, 5.4), (left, 5.4))

    via = Via("USB_N", 2, 5, 0.3, 0.5, "T", "B")
    plane = CopperPolygon(
        "GND", "G", ((0, 0), (10, 0), (10, 10), (0, 10)), (box(1.6, 2.4),)
    )
    board = BoardGeometry(
        name="fanout",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("T", "G", "B"))],
        nets={"USB_N": NetInfo("USB_N"), "GND": NetInfo("GND", is_ground=True)},
        traces=[
            TraceSegment("USB_N", "T", (2, 5), (2.2, 5), 0.15),
            TraceSegment("USB_N", "T", (8, 5), (2.2, 5), 0.15),
        ],
        vias=[via],
        polygons=[plane],
    )

    if indexed:
        # Exercise the spatial-index path (64+ segments) with covered traces.
        board.traces[:0] = [
            TraceSegment("USB_N", "T", (1, 1 + i / 32), (9, 1 + i / 32), 0.02)
            for i in range(64)
        ]

    def gaps():
        result = scan_return_geometry(board, merge_radius_mm=0)
        return [c for c in result.crossings if c.kind != ReturnPathIssueKind.LAYER_TRANSITION]

    assert not gaps()
    board.vias = [replace(via, net="OTHER")]
    assert gaps()
    board.vias = [via, replace(via, net="OTHER", x_mm=2.45)]
    assert gaps()
    board.vias = [via]
    board.polygons = [replace(plane, holes_mm=(box(1.6, 3.5),))]
    assert len(gaps()) == 2
    board.polygons = [replace(plane, holes_mm=(*plane.holes_mm, box(4, 4.1)))]
    remaining = gaps()
    assert len(remaining) == 1 and remaining[0].kind == ReturnPathIssueKind.SPLIT_CROSSING
    assert math.isclose(remaining[0].length_mm, 0.25, abs_tol=1e-6)
    board.polygons = [plane]
    board.traces.pop()
    assert gaps()  # Entire trace ends in the void.
