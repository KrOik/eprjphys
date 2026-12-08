"""Unit tests for high-speed trace reference-plane split & return-path pre-check."""

from __future__ import annotations

import math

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
