"""Parity and batching regression tests for ``solvers/padcheck_2d.py``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from shapely import STRtree

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers import padcheck_2d
from eprjphys.solvers.padcheck_2d import run_padcheck

DEMO_BOARD = (
    Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _base_board(width: float = 120.0, height: float = 80.0) -> BoardGeometry:
    return BoardGeometry(
        name="padcheck_parity_synthetic",
        stackup=[
            StackupLayer("Top Layer", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bottom Layer", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(_rect(0.0, 0.0, width, height)),
    )


def _synthetic_all_rules_board() -> BoardGeometry:
    """Build a board that deterministically triggers all padcheck clearance codes."""
    board = _base_board(width=120.0, height=80.0)
    board.pads = [
        # SAME_NET_OVERLAP (error): diff components, same net, overlapping
        Pad("C1", "1", "GND", "Top Layer", 10.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        Pad("C2", "1", "GND", "Top Layer", 10.6, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        # SAME_NET_GAP (warning): diff components, same net, 0.05 mm gap (< 0.10 mm)
        Pad("C3", "1", "VCC", "Top Layer", 20.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        Pad("C4", "1", "VCC", "Top Layer", 21.05, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        # SHORT (error & warning): diff components, diff nets
        Pad("R1", "1", "N1", "Top Layer", 30.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        Pad("R2", "1", "N2", "Top Layer", 31.10, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        Pad("R3", "1", "N3", "Top Layer", 32.28, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        # INTRA (error & warning): same component, diff pins
        Pad("U1", "1", "P1", "Top Layer", 45.0, 10.0, 0.4, 0.8, solder_mask_expansion_mm=0.0),
        Pad("U1", "2", "P2", "Top Layer", 45.45, 10.0, 0.4, 0.8, solder_mask_expansion_mm=0.0),
        Pad("U1", "3", "P3", "Top Layer", 45.95, 10.0, 0.4, 0.8, solder_mask_expansion_mm=0.0),
        # Same component, same pin split pad (must be ignored)
        Pad("U2", "1", "GND", "Top Layer", 55.0, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        Pad("U2", "1", "GND", "Top Layer", 55.4, 10.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        # PAD_VIA + HOLE_PAD target pad
        Pad("R4", "1", "SIGA", "Top Layer", 10.0, 30.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
        # MASK_MERGE (error)
        Pad("R5", "1", "MA", "Top Layer", 30.0, 30.0, 1.0, 1.0, solder_mask_expansion_mm=0.12),
        Pad("R6", "1", "MB", "Top Layer", 31.22, 30.0, 1.0, 1.0, solder_mask_expansion_mm=0.12),
        # MASK_DAM (warning)
        Pad("R7", "1", "MC", "Top Layer", 45.0, 30.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
        Pad("R8", "1", "MD", "Top Layer", 46.22, 30.0, 1.0, 1.0, solder_mask_expansion_mm=0.08),
        # Pad near copper polygon (pour_pad SHORT)
        Pad("R9", "1", "PP1", "Top Layer", 80.0, 50.0, 1.0, 1.0, solder_mask_expansion_mm=0.0),
    ]
    board.vias = [
        # PAD_VIA + HOLE_PAD against R4.1, and HOLE_HOLE against second via
        Via(
            "SIGB", 10.80, 30.0, drill_mm=0.30, pad_mm=0.55,
            start_layer="Top Layer", end_layer="Bottom Layer",
        ),
        Via(
            "SIGB", 11.20, 30.0, drill_mm=0.30, pad_mm=0.55,
            start_layer="Top Layer", end_layer="Bottom Layer",
        ),
        # Via near copper polygon (pour_via PAD_VIA)
        Via(
            "PV1", 80.0, 55.0, drill_mm=0.30, pad_mm=0.60,
            start_layer="Top Layer", end_layer="Bottom Layer",
        ),
    ]
    board.traces = [
        # TRACK_CLEAR error + warning (track_track)
        TraceSegment("T1", "Top Layer", (10.0, 50.0), (25.0, 50.0), 0.20),
        TraceSegment("T2", "Top Layer", (10.0, 50.30), (25.0, 50.30), 0.20),
        TraceSegment("T3", "Top Layer", (10.0, 50.68), (25.0, 50.68), 0.20),
        # Degenerate zero-length trace (fallback to trace_polygon)
        TraceSegment("T_DEG", "Top Layer", (35.0, 50.0), (35.0, 50.0), 0.30),
        # Zero-width trace (must be skipped)
        TraceSegment("T_ZERO", "Top Layer", (40.0, 50.0), (45.0, 50.0), 0.0),
        # Track near copper polygon (pour_track TRACK_CLEAR)
        TraceSegment("PT1", "Top Layer", (80.0, 60.0), (85.0, 60.0), 0.20),
    ]
    board.polygons = [
        CopperPolygon("POUR_A", "Top Layer", _rect(78.0, 48.0, 86.0, 62.0)),
        CopperPolygon("POUR_B", "Top Layer", _rect(86.10, 48.0, 92.0, 62.0)),
    ]
    return board


def test_demo_board_padcheck_parity_and_determinism() -> None:
    board = load_board(DEMO_BOARD)
    rep1 = run_padcheck(board)
    rep2 = run_padcheck(board)

    assert json.dumps(rep1, sort_keys=True) == json.dumps(rep2, sort_keys=True)
    assert rep1["summary"] == {
        "errors": 8,
        "warnings": 0,
        "infos": 0,
        "skipped": 0,
        "bodies_checked": 0,
        "cutouts_checked": 0,
        "holes_checked": 139,
        "pads_checked": 175,
        "traces_checked": 883,
        "vias_checked": 85,
    }
    assert len(rep1["findings"]) == 8
    assert all(f["severity"] == "error" for f in rep1["findings"])


def test_synthetic_board_triggers_all_clearance_codes_deterministically() -> None:
    board = _synthetic_all_rules_board()
    rep = run_padcheck(board)
    codes = {f["code"] for f in rep["findings"]}
    expected_codes = {
        "SAME_NET_OVERLAP",
        "SAME_NET_GAP",
        "SHORT",
        "INTRA",
        "PAD_VIA",
        "HOLE_PAD",
        "HOLE_HOLE",
        "MASK_MERGE",
        "MASK_DAM",
        "TRACK_CLEAR",
    }
    assert expected_codes.issubset(codes)
    # Zero-width trace skipped, degenerate zero-length trace counted.
    assert rep["summary"]["traces_checked"] == len(board.traces) - 1
    assert json.dumps(run_padcheck(board), sort_keys=True) == json.dumps(rep, sort_keys=True)


def test_batch_queries_and_lazy_metadata_regression(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure STRtree.query is batched, trace_polygon skipped for normal traces, _midpoint lazy."""
    board = _base_board(width=200.0, height=160.0)
    # 80 well-spaced pads, 60 vias, 160 normal traces, 24 polygons -> zero violations
    board.pads = [
        Pad(
            f"R{i}",
            "1",
            f"N{i}",
            "Top Layer" if i % 2 == 0 else "Bottom Layer",
            10.0 + (i % 16) * 10.0,
            10.0 + (i // 16) * 10.0,
            1.0,
            1.0,
        )
        for i in range(80)
    ]
    board.vias = [
        Via(
            f"VN{i}",
            15.0 + (i % 15) * 10.0,
            70.0 + (i // 15) * 10.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="Top Layer",
            end_layer="Bottom Layer",
        )
        for i in range(60)
    ]
    board.traces = [
        TraceSegment(
            f"TN{i}",
            "Top Layer" if i % 2 == 0 else "Bottom Layer",
            (10.0 + (i % 16) * 10.0, 115.0 + (i // 16) * 3.0),
            (15.0 + (i % 16) * 10.0, 115.0 + (i // 16) * 3.0),
            0.2,
        )
        for i in range(160)
    ]
    board.polygons = [
        CopperPolygon(
            f"PN{i}",
            "Top Layer" if i % 2 == 0 else "Bottom Layer",
            _rect(
                10.0 + (i % 12) * 14.0,
                148.0 + (i // 12) * 5.0,
                15.0 + (i % 12) * 14.0,
                150.0 + (i // 12) * 5.0,
            ),
        )
        for i in range(24)
    ]

    counts = {"query": 0, "trace_polygon": 0, "_midpoint": 0}
    orig_query = STRtree.query
    orig_trace_polygon = padcheck_2d.trace_polygon
    orig_midpoint = padcheck_2d._midpoint

    def _counted_query(self, *args, **kwargs):
        counts["query"] += 1
        return orig_query(self, *args, **kwargs)

    def _counted_trace_polygon(*args, **kwargs):
        counts["trace_polygon"] += 1
        return orig_trace_polygon(*args, **kwargs)

    def _counted_midpoint(*args, **kwargs):
        counts["_midpoint"] += 1
        return orig_midpoint(*args, **kwargs)

    monkeypatch.setattr(STRtree, "query", _counted_query)
    monkeypatch.setattr(padcheck_2d, "trace_polygon", _counted_trace_polygon)
    monkeypatch.setattr(padcheck_2d, "_midpoint", _counted_midpoint)

    rep = run_padcheck(board)
    assert rep["findings"] == []
    # Scalar queries would make > 500 calls; batched chunked queries stay < 35.
    assert counts["query"] < 35
    assert counts["trace_polygon"] == 0
    assert counts["_midpoint"] == 0

    # Adding 1 degenerate zero-length trace + 1 zero-width trace should invoke trace_polygon once.
    board.traces.append(TraceSegment("DEG", "Top Layer", (180.0, 150.0), (180.0, 150.0), 0.25))
    board.traces.append(TraceSegment("ZERO", "Top Layer", (185.0, 150.0), (190.0, 150.0), 0.0))
    counts["trace_polygon"] = 0
    counts["_midpoint"] = 0
    rep2 = run_padcheck(board)
    assert rep2["findings"] == []
    assert counts["trace_polygon"] == 1
    assert counts["_midpoint"] == 0
