"""Equivalence, cache-isolation, and scaling regression tests for diff geometry rules."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
from shapely.geometry.base import BaseGeometry

from eprjphys.adapters import load_board
from eprjphys.core.ir import CopperPolygon, TraceSegment
from eprjphys.solvers import diff_geometry_rules as dgr

DEMO_BOARD_PATH = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"

# Exact baseline findings on src/eprjphys/demo/eprjphys_demo.epro2 (39 findings).
EXPECTED_DEMO_FINDINGS: list[tuple[Any, ...]] = [
    (
        "SI_DIFF_ASYMMETRIC_FANOUT",
        "error",
        True,
        "Top Layer",
        "USB_D+_PA12",
        "H5",
        2.928446,
        0.0,
        (21.59, 3.81),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "3V3",
        None,
        90.0,
        120.0,
        (10.922, 17.018),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "3V3",
        None,
        90.0,
        120.0,
        (23.114, 5.969),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "3V3",
        None,
        90.0,
        120.0,
        (27.982, 5.969),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "3V3",
        None,
        90.0,
        120.0,
        (44.831, 6.096),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        90.0,
        120.0,
        (19.431, 9.588),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        90.0,
        120.0,
        (19.431, 9.766),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        45.00045,
        120.0,
        (19.816, 9.766),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        45.0,
        120.0,
        (20.658, 9.766),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        90.0,
        120.0,
        (20.955, 9.588),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "GND",
        None,
        90.0,
        120.0,
        (20.955, 9.766),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Bottom Layer",
        "USB_D+_PA12",
        None,
        90.0,
        120.0,
        (9.196, 10.414),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Top Layer",
        "GND",
        None,
        45.0,
        120.0,
        (35.814, 12.154),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Top Layer",
        "GND",
        None,
        45.0,
        120.0,
        (36.576, 11.862),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Top Layer",
        "GND",
        None,
        44.998732,
        120.0,
        (38.301, 11.303),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Top Layer",
        "GND",
        None,
        45.0,
        120.0,
        (40.356, 11.303),
    ),
    (
        "SI_TRACE_RIGHT_OR_ACUTE_ANGLE",
        "error",
        True,
        "Top Layer",
        "GND",
        None,
        45.001284,
        120.0,
        (41.148, 14.751),
    ),
    (
        "SI_XTAL_BODY_KEEPOUT",
        "error",
        True,
        "Top Layer",
        None,
        "X3",
        5.0,
        0.0,
        (39.161987, 13.644131),
    ),
    (
        "SI_XTAL_BODY_KEEPOUT",
        "error",
        True,
        "Top Layer",
        None,
        "X5",
        3.0,
        0.0,
        (39.116, 9.017),
    ),
    (
        "SI_DIFF_ASYMMETRIC_FANOUT",
        "warning",
        False,
        None,
        "USB_D+_PA12",
        "USB1",
        None,
        None,
        None,
    ),
    (
        "SI_MEANDER_GEOMETRY",
        "warning",
        False,
        "Bottom Layer",
        "USB_D+_PA12",
        None,
        1.651,
        4.530014,
        (5.207, 12.4206),
    ),
    (
        "SI_MEANDER_GEOMETRY",
        "warning",
        False,
        "Bottom Layer",
        "USB_D-_PA11",
        None,
        0.975203,
        4.530014,
        (4.6863, 11.9507),
    ),
    (
        "SI_MEANDER_GEOMETRY",
        "warning",
        False,
        "Bottom Layer",
        "USB_D-_PA11",
        None,
        0.9398,
        4.530014,
        (5.090465, 12.065),
    ),
    (
        "SI_MEANDER_GEOMETRY",
        "warning",
        False,
        "Bottom Layer",
        "USB_D-_PA11",
        None,
        2.067705,
        4.530014,
        (6.868305, 11.647735),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Bottom Layer",
        "VBAT",
        None,
        0.254,
        0.3,
        (26.67, 16.880105),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "+5V",
        None,
        0.254,
        0.3,
        (10.891632, 7.747),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "3V3",
        None,
        0.254,
        0.3,
        (23.391915, 11.938),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "3V3",
        None,
        0.2794,
        0.3,
        (28.815322, 14.707994),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "3V3",
        None,
        0.254,
        0.3,
        (31.155977, 10.922),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "VBAT",
        None,
        0.254,
        0.3,
        (38.564812, 20.955),
    ),
    (
        "SI_PWR_THIN_FEED",
        "warning",
        False,
        "Top Layer",
        "VBAT",
        None,
        0.254,
        0.3,
        (29.985371, 11.8364),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.271474,
        0.0,
        (10.866204, 16.771704),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.777613,
        0.0,
        (10.414, 17.018),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.58321,
        0.0,
        (10.541, 17.018),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.381,
        0.0,
        (10.922, 17.018),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.777613,
        0.0,
        (11.43, 17.018),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        1.066228,
        0.0,
        (44.069, 6.096),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Bottom Layer",
        "3V3",
        None,
        0.573222,
        0.0,
        (44.831, 6.096),
    ),
    (
        "SI_SAME_NET_REDUNDANT_LOOP",
        "warning",
        False,
        "Top Layer",
        "GND",
        None,
        0.353499,
        0.0,
        (36.195, 11.22575),
    ),
]

EXPECTED_DEMO_FINDINGS_SHA256 = (
    "630a8dfb768aa7644b43b4043ee8cc70c84c0a6fc5016e9bd367a61bdcb87c9f"
)


def _round_floats(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, list):
        return [_round_floats(item) for item in value]
    if isinstance(value, tuple):
        return [_round_floats(item) for item in value]
    if isinstance(value, dict):
        return {k: _round_floats(v) for k, v in value.items()}
    return value


@pytest.fixture(scope="module")
def demo_board():
    return load_board(DEMO_BOARD_PATH)


def _tile_board(board, nx: int, ny: int, dx: float = 120.0, dy: float = 120.0):
    traces, pads, vias, polygons, components, keepouts = [], [], [], [], [], []
    for ix in range(nx):
        for iy in range(ny):
            ox, oy = ix * dx, iy * dy
            suf = "" if (ix == 0 and iy == 0) else f"_T{ix}_{iy}"

            def rr(r: str, _suf: str = suf) -> str:
                return f"{r}{_suf}" if (r and _suf) else r

            for t in board.traces:
                traces.append(
                    dataclasses.replace(
                        t,
                        start_mm=(t.start_mm[0] + ox, t.start_mm[1] + oy),
                        end_mm=(t.end_mm[0] + ox, t.end_mm[1] + oy),
                        arc_mid_mm=(t.arc_mid_mm[0] + ox, t.arc_mid_mm[1] + oy)
                        if t.arc_mid_mm
                        else None,
                    )
                )
            for p in board.pads:
                cpolys = tuple(
                    dataclasses.replace(
                        cp,
                        exterior_mm=tuple((x + ox, y + oy) for x, y in cp.exterior_mm),
                        holes_mm=tuple(tuple((x + ox, y + oy) for x, y in h) for h in cp.holes_mm),
                    )
                    for cp in p.copper_polygons
                )
                pads.append(
                    dataclasses.replace(
                        p,
                        refdes=rr(p.refdes),
                        x_mm=p.x_mm + ox,
                        y_mm=p.y_mm + oy,
                        copper_polygons=cpolys,
                    )
                )
            for v in board.vias:
                vias.append(
                    dataclasses.replace(
                        v,
                        x_mm=v.x_mm + ox,
                        y_mm=v.y_mm + oy,
                    )
                )
            for poly in board.polygons:
                shifted_holes = tuple(
                    tuple((x + ox, y + oy) for x, y in h) for h in poly.holes_mm
                )
                polygons.append(
                    dataclasses.replace(
                        poly,
                        exterior_mm=tuple((x + ox, y + oy) for x, y in poly.exterior_mm),
                        holes_mm=shifted_holes,
                    )
                )
            for c in board.components:
                shifted_fg = tuple(
                    dataclasses.replace(
                        fg,
                        paths_mm=tuple(
                            tuple((x + ox, y + oy) for x, y in path) for path in fg.paths_mm
                        ),
                    )
                    for fg in c.footprint_graphics
                )
                components.append(
                    dataclasses.replace(
                        c,
                        refdes=rr(c.refdes),
                        x_mm=c.x_mm + ox,
                        y_mm=c.y_mm + oy,
                        footprint_graphics=shifted_fg,
                    )
                )
            for ko in board.keepouts:
                keepouts.append(
                    dataclasses.replace(
                        ko,
                        exterior_mm=tuple((x + ox, y + oy) for x, y in ko.exterior_mm),
                    )
                )
    return dataclasses.replace(
        board,
        name=f"{board.name}_{nx}x{ny}",
        traces=traces,
        pads=pads,
        vias=vias,
        polygons=polygons,
        components=components,
        keepouts=keepouts,
    )


def test_demo_board_exact_39_findings_equivalence(demo_board):
    report = dgr.evaluate_diff_geometry_rules(demo_board)

    assert report.pairs_checked == 1
    assert report.xtal_components == ("X3", "X5")
    assert report.xtal_nets == ("OSC32_IN", "OSC32_OUT", "OSC_IN", "OSC_OUT")
    assert report.esd_pin_pairs == ()
    assert len(report.findings) == 39

    actual_summary = [
        (
            f.rule_id,
            f.severity,
            f.blocking,
            f.layer,
            f.net,
            f.refdes,
            round(f.measured, 6) if f.measured is not None else None,
            round(f.limit, 6) if f.limit is not None else None,
            tuple(round(c, 6) for c in f.at_mm) if f.at_mm is not None else None,
        )
        for f in report.findings
    ]
    assert actual_summary == EXPECTED_DEMO_FINDINGS

    serialized = json.dumps(
        _round_floats([dataclasses.asdict(f) for f in report.findings]),
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    actual_sha = hashlib.sha256(serialized.encode()).hexdigest()
    assert actual_sha == EXPECTED_DEMO_FINDINGS_SHA256


def test_per_run_cache_respects_board_mutations():
    board = load_board(DEMO_BOARD_PATH)
    before = dgr.evaluate_diff_geometry_rules(
        board, rules=[dgr.SI_TRACE_RIGHT_OR_ACUTE_ANGLE]
    )
    before_count = len(before.findings)

    # Mutate board.traces in-place between evaluations to add a new 90-degree corner.
    board.traces.extend(
        [
            TraceSegment(
                net="MUT_TEST_NET",
                layer="Top Layer",
                start_mm=(100.0, 100.0),
                end_mm=(105.0, 100.0),
                width_mm=0.2,
            ),
            TraceSegment(
                net="MUT_TEST_NET",
                layer="Top Layer",
                start_mm=(105.0, 100.0),
                end_mm=(105.0, 105.0),
                width_mm=0.2,
            ),
        ]
    )
    after_trace = dgr.evaluate_diff_geometry_rules(
        board, rules=[dgr.SI_TRACE_RIGHT_OR_ACUTE_ANGLE]
    )
    assert len(after_trace.findings) == before_count + 1
    assert any(f.net == "MUT_TEST_NET" for f in after_trace.findings)

    # Now cover that corner with a same-net copper pour; fresh per-run cache must see it.
    board.polygons.append(
        CopperPolygon(
            net="MUT_TEST_NET",
            layer="Top Layer",
            exterior_mm=(
                (104.0, 99.0),
                (106.0, 99.0),
                (106.0, 101.0),
                (104.0, 101.0),
            ),
        )
    )
    after_pour = dgr.evaluate_diff_geometry_rules(
        board, rules=[dgr.SI_TRACE_RIGHT_OR_ACUTE_ANGLE]
    )
    assert not any(f.net == "MUT_TEST_NET" for f in after_pour.findings)


def test_geometry_build_call_counts_bounded(demo_board, monkeypatch):
    counts = {"_copper_poly_geom": 0, "_pad_geom": 0, "buffer": 0}
    orig_cpg = dgr._copper_poly_geom
    orig_pg = dgr._pad_geom
    orig_buf = BaseGeometry.buffer

    def wrap_cpg(*args, **kwargs):
        counts["_copper_poly_geom"] += 1
        return orig_cpg(*args, **kwargs)

    def wrap_pg(*args, **kwargs):
        counts["_pad_geom"] += 1
        return orig_pg(*args, **kwargs)

    def wrap_buf(self, *args, **kwargs):
        counts["buffer"] += 1
        return orig_buf(self, *args, **kwargs)

    monkeypatch.setattr(dgr, "_copper_poly_geom", wrap_cpg)
    monkeypatch.setattr(dgr, "_pad_geom", wrap_pg)
    monkeypatch.setattr(BaseGeometry, "buffer", wrap_buf)

    report = dgr.evaluate_diff_geometry_rules(demo_board)
    assert len(report.findings) == 39

    unique_poly_ids = {id(p) for p in demo_board.polygons}
    for pad in demo_board.pads:
        for cp in pad.copper_polygons:
            if hasattr(cp, "exterior_mm"):
                unique_poly_ids.add(id(cp))

    # Baseline was 2,539 _copper_poly_geom calls, 1,429 _pad_geom calls, 2,638 buffer calls.
    assert counts["_copper_poly_geom"] <= len(unique_poly_ids)
    assert counts["_pad_geom"] <= len(demo_board.pads)
    assert counts["buffer"] < 900


def test_4x_tiled_scaling_stays_below_quadratic(demo_board, monkeypatch):
    board_4x = _tile_board(demo_board, 2, 2)

    # Deterministic check: buffer call count in _check_xtal_body_keepout must scale linearly (~4x),
    # not quadratically (~16x).
    orig_buf = BaseGeometry.buffer

    def _count_xtal_buffers(board) -> int:
        buf_calls = 0

        def wrap_buf(self, *args, **kwargs):
            nonlocal buf_calls
            buf_calls += 1
            return orig_buf(self, *args, **kwargs)

        monkeypatch.setattr(BaseGeometry, "buffer", wrap_buf)
        try:
            dgr._check_xtal_body_keepout(board, net_filter=None)
        finally:
            monkeypatch.setattr(BaseGeometry, "buffer", orig_buf)
        return buf_calls

    buf_1x = _count_xtal_buffers(demo_board)
    buf_4x = _count_xtal_buffers(board_4x)
    assert buf_4x <= max(buf_1x * 5, buf_1x + 20)

    # Wall-time scaling check: both passes stay well below quadratic growth on 4x tiled board.
    def _median_ms(fn, reps: int = 3) -> float:
        fn()
        samples = []
        for _ in range(reps):
            t0 = time.perf_counter()
            fn()
            samples.append((time.perf_counter() - t0) * 1000.0)
        return statistics.median(samples)

    xtal_1x = _median_ms(lambda: dgr._check_xtal_body_keepout(demo_board, net_filter=None))
    xtal_4x = _median_ms(lambda: dgr._check_xtal_body_keepout(board_4x, net_filter=None))
    angle_1x = _median_ms(
        lambda: dgr._check_trace_right_or_acute_angle(demo_board, net_filter=None)
    )
    angle_4x = _median_ms(
        lambda: dgr._check_trace_right_or_acute_angle(board_4x, net_filter=None)
    )

    assert xtal_4x / max(xtal_1x, 1e-3) < 8.0
    assert angle_4x / max(angle_1x, 1e-3) < 6.5
