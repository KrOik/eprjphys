"""Equivalence and performance regression tests for indexed 2D-field impedance scanning."""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers import xs_field_2d
from eprjphys.solvers.impedance import (
    DEFAULT_ETCH_FACTOR,
    DEFAULT_SOLDERMASK_C1_MM,
    DEFAULT_SOLDERMASK_C2_MM,
    DEFAULT_SOLDERMASK_C3_MM,
    DEFAULT_SOLDERMASK_ER,
    _resolve_layer_transmission_geometry,
    scan_board_impedance,
)
from eprjphys.solvers.xs_field_2d import (
    ReferenceCopperIndex,
    extract_cross_section,
    solve_cross_section,
)


def _rect(x0: float, y0: float, x1: float, y1: float) -> tuple[tuple[float, float], ...]:
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def _octagon_hole(cx: float, cy: float, r: float) -> tuple[tuple[float, float], ...]:
    return tuple(
        (
            cx + r * math.cos(2.0 * math.pi * k / 8.0),
            cy + r * math.sin(2.0 * math.pi * k / 8.0),
        )
        for k in range(8)
    )


def _coated_geom(board: BoardGeometry, layer: str):
    base = _resolve_layer_transmission_geometry(board, layer, default_er=4.2)
    return replace(
        base,
        include_soldermask=True,
        soldermask_er=DEFAULT_SOLDERMASK_ER,
        soldermask_c1_mm=DEFAULT_SOLDERMASK_C1_MM,
        soldermask_c2_mm=DEFAULT_SOLDERMASK_C2_MM,
        soldermask_c3_mm=DEFAULT_SOLDERMASK_C3_MM,
        etch_factor=DEFAULT_ETCH_FACTOR,
    )


def test_indexed_cross_section_and_scan_equivalence() -> None:
    """Test 1: Indexed ReferenceCopperIndex + 1 um quantization matches unindexed within <0.1%."""
    stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("PP1", 2, "dielectric", 0.18e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner1_GND", 3, "copper", 35e-6),
        StackupLayer("Core1", 4, "dielectric", 0.22e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner2_SIG", 5, "copper", 35e-6),
        StackupLayer("PP2", 6, "dielectric", 0.22e-3, "FR4", permittivity=4.2),
        StackupLayer("Bottom_GND", 7, "copper", 35e-6),
    ]

    # 1. Microstrip with coplanar ground pour (with sub-micron 4e-7 mm jitter along pour edge)
    w_cpwg = 0.26
    g_cpwg = 0.18
    y_cpwg = 10.0
    half_c = 0.5 * w_cpwg + g_cpwg
    cpwg_segs = [
        TraceSegment(
            "SYS_CLK", "TopLayer", (5.0 + 5.0 * i, y_cpwg), (10.0 + 5.0 * i, y_cpwg), w_cpwg
        )
        for i in range(4)
    ]

    # 2. Microstrip over slotted reference ground plane on Inner1_GND
    w_slot = 0.30
    y_slot = 25.0
    slot_seg = TraceSegment("SPI_CLK", "TopLayer", (5.0, y_slot), (25.0, y_slot), w_slot)
    open_void_seg = TraceSegment("QSPI_CLK", "TopLayer", (45.0, y_slot), (55.0, y_slot), w_slot)

    # 3. Differential stripline on Inner2_SIG between Inner1_GND and Bottom_GND
    w_diff = 0.16
    s_diff = 0.18
    y_pos = 15.0
    y_neg = y_pos - (w_diff + s_diff)
    diff_pos = TraceSegment("PCIE_TX0_P", "Inner2_SIG", (5.0, y_pos), (25.0, y_pos), w_diff)
    diff_neg = TraceSegment("PCIE_TX0_N", "Inner2_SIG", (5.0, y_neg), (25.0, y_neg), w_diff)

    polygons = [
        # Coplanar GND pours flanking SYS_CLK on TopLayer (with 3e-7 mm sub-um jitter)
        CopperPolygon(
            "GND",
            "TopLayer",
            ((0.0, y_cpwg + half_c), (30.0, y_cpwg + half_c + 3.0e-7), (30.0, 18.0), (0.0, 18.0)),
        ),
        CopperPolygon(
            "GND",
            "TopLayer",
            ((0.0, 2.0), (30.0, 2.0), (30.0, y_cpwg - half_c - 3.0e-7), (0.0, y_cpwg - half_c)),
        ),
        # Inner1_GND plane covering x in [0, 35] with a 0.60 mm wide slot under SPI_CLK at y=25
        # (and intentionally absent for x > 35 so open_void_seg at x=45..55 sees a full-width slot)
        CopperPolygon(
            "GND",
            "Inner1_GND",
            _rect(0.0, 0.0, 35.0, 40.0),
            holes_mm=(_rect(2.0, y_slot - 0.30, 30.0, y_slot + 0.30),),
        ),
        # Solid Bottom_GND under stripline region
        CopperPolygon("GND", "Bottom_GND", _rect(0.0, 0.0, 35.0, 40.0)),
    ]

    board = BoardGeometry(
        name="field2d_equiv_board",
        stackup=stackup,
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=polygons,
        traces=[*cpwg_segs, slot_seg, open_void_seg, diff_pos, diff_neg],
    )

    idx = ReferenceCopperIndex(board)
    assert idx.has_layer("TopLayer")
    assert idx.has_layer("Inner1_GND")
    assert idx.has_layer("Bottom_GND")
    assert not idx.has_layer("Inner2_SIG")

    top_geom = _coated_geom(board, "TopLayer")
    in2_geom = _coated_geom(board, "Inner2_SIG")

    # (a) Sub-micron pour drift along straight CPWG trace collapses to 1 unique CrossSection2D
    cpwg_indexed_sections = {
        extract_cross_section(board, seg, top_geom, copper_index=idx, interval_digits=3)
        for seg in cpwg_segs
    }
    assert len(cpwg_indexed_sections) == 1

    # (b) Direct extract_cross_section + solve_cross_section equivalence (< 0.1%)
    xs_cpwg_raw = extract_cross_section(board, cpwg_segs[0], top_geom)
    xs_cpwg_idx = extract_cross_section(
        board, cpwg_segs[0], top_geom, copper_index=idx, interval_digits=3
    )
    res_cpwg_raw = solve_cross_section(xs_cpwg_raw, resolution=6, cache_size=0)
    res_cpwg_idx = solve_cross_section(xs_cpwg_idx, resolution=6, cache_size=0)
    assert res_cpwg_idx["z0_ohm"] == pytest.approx(res_cpwg_raw["z0_ohm"], rel=1.0e-3)

    xs_slot_raw = extract_cross_section(board, slot_seg, top_geom)
    xs_slot_idx = extract_cross_section(
        board, slot_seg, top_geom, copper_index=idx, interval_digits=3
    )
    assert xs_slot_idx.slots_mm
    res_slot_raw = solve_cross_section(xs_slot_raw, resolution=6, cache_size=0)
    res_slot_idx = solve_cross_section(xs_slot_idx, resolution=6, cache_size=0)
    assert res_slot_idx["z0_ohm"] == pytest.approx(res_slot_raw["z0_ohm"], rel=1.0e-3)

    # Full-extent slot when reference layer has copper elsewhere on board, none intersecting line
    xs_void_raw = extract_cross_section(board, open_void_seg, top_geom)
    xs_void_idx = extract_cross_section(
        board, open_void_seg, top_geom, copper_index=idx, interval_digits=3
    )
    assert len(xs_void_idx.slots_mm) == 1
    res_void_raw = solve_cross_section(xs_void_raw, resolution=6, cache_size=0)
    res_void_idx = solve_cross_section(xs_void_idx, resolution=6, cache_size=0)
    assert res_void_idx["z0_ohm"] == pytest.approx(res_void_raw["z0_ohm"], rel=1.0e-3)
    assert res_slot_idx["z0_ohm"] > res_cpwg_idx["z0_ohm"]

    xs_diff_raw = extract_cross_section(
        board, diff_pos, in2_geom, gap_mm=s_diff, partner_width_mm=w_diff
    )
    xs_diff_idx = extract_cross_section(
        board,
        diff_pos,
        in2_geom,
        gap_mm=s_diff,
        partner_width_mm=w_diff,
        copper_index=idx,
        interval_digits=3,
    )
    res_diff_raw = solve_cross_section(xs_diff_raw, resolution=6, cache_size=0)
    res_diff_idx = solve_cross_section(xs_diff_idx, resolution=6, cache_size=0)
    assert res_diff_idx["z_diff_ohm"] == pytest.approx(res_diff_raw["z_diff_ohm"], rel=1.0e-3)
    assert res_diff_idx["z0_ohm"] == pytest.approx(res_diff_raw["z0_ohm"], rel=1.0e-3)

    # (c) End-to-end scan_board_impedance(..., solver="field_2d") equivalence (< 0.1%)
    report = scan_board_impedance(
        board,
        nets=["SYS_CLK", "SPI_CLK", "QSPI_CLK", "PCIE_TX0_P", "PCIE_TX0_N"],
        solver="field_2d",
        field_resolution=6,
        auto_detect_stackup=False,
    )
    se_by_net = {c.net: c for c in report.single_ended_checks}
    dp_by_name = {c.pair_name: c for c in report.diff_pair_checks}

    assert se_by_net["SYS_CLK"].z0_ohm == pytest.approx(res_cpwg_raw["z0_ohm"], rel=1.0e-3)
    assert se_by_net["SPI_CLK"].z0_ohm == pytest.approx(res_slot_raw["z0_ohm"], rel=1.0e-3)
    assert se_by_net["QSPI_CLK"].z0_ohm == pytest.approx(res_void_raw["z0_ohm"], rel=1.0e-3)
    assert dp_by_name["PCIE_TX0"].z_diff_ohm == pytest.approx(
        res_diff_raw["z_diff_ohm"], rel=1.0e-3
    )


def test_field2d_scan_performance_multi_polygon_poured_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test 2: Complex multi-hole poured board with 180 segments reuses ReferenceCopperIndex and deduplicates 2D solves.

    Wall-clock latency for this workload is measured in scripts/benchmark_impedance_field2d.py.
    """
    stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("PP1", 2, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner1_GND", 3, "copper", 35e-6),
        StackupLayer("Core", 4, "dielectric", 1.00e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner2_PWR", 5, "copper", 35e-6),
        StackupLayer("PP2", 6, "dielectric", 0.20e-3, "FR4", permittivity=4.2),
        StackupLayer("BottomLayer", 7, "copper", 35e-6),
    ]

    polygons: list[CopperPolygon] = []
    # 32 multi-hole reference plane tiles on Inner1_GND and Inner2_PWR (800 antipad holes total)
    for layer, net_name in (("Inner1_GND", "GND"), ("Inner2_PWR", "VDD_3V3")):
        for gx in range(4):
            for gy in range(4):
                x0, y0 = gx * 25.0, gy * 20.0
                holes = tuple(
                    _octagon_hole(x0 + 3.0 + 4.5 * hx, y0 + 2.5 + 3.5 * hy, 0.35)
                    for hx in range(5)
                    for hy in range(5)
                )
                polygons.append(
                    CopperPolygon(
                        net=net_name,
                        layer=layer,
                        exterior_mm=_rect(x0 + 0.1, y0 + 0.1, x0 + 24.9, y0 + 19.9),
                        holes_mm=holes,
                    )
                )

    traces: list[TraceSegment] = []
    # 6 single-ended high-speed clock lanes x 15 segments = 90 segments (with CPWG guard pours)
    for lane in range(6):
        y_c = 4.0 + lane * 6.0
        net = f"DDR_CLK{lane}"
        w = 0.28
        g = 0.20
        half_ch = 0.5 * w + g
        # Segmented coplanar ground strips above and below the channel with 1e-6 mm vertex jitter
        polygons.append(
            CopperPolygon(
                "GND",
                "TopLayer",
                (
                    (2.0, y_c + half_ch),
                    (92.0, y_c + half_ch + 4.0e-7),
                    (92.0, y_c + half_ch + 1.8),
                    (2.0, y_c + half_ch + 1.8),
                ),
                holes_mm=tuple(
                    _octagon_hole(8.0 + 6.0 * k, y_c + half_ch + 0.9, 0.25) for k in range(12)
                ),
            )
        )
        polygons.append(
            CopperPolygon(
                "GND",
                "TopLayer",
                (
                    (2.0, y_c - half_ch - 1.8),
                    (92.0, y_c - half_ch - 1.8),
                    (92.0, y_c - half_ch - 4.0e-7),
                    (2.0, y_c - half_ch),
                ),
            )
        )
        for s_idx in range(15):
            xs0 = 5.0 + s_idx * 5.5
            traces.append(
                TraceSegment(net, "TopLayer", (xs0, y_c), (xs0 + 5.5, y_c), w)
            )

    # 3 differential pairs on BottomLayer x 2 nets x 15 segments = 90 segments -> 180 segments total
    for pair_idx, base in enumerate(("PCIE_TX0", "USB_HS", "HDMI_D0")):
        y_p = 45.0 + pair_idx * 8.0
        w_d = 0.20
        s_d = 0.16
        y_n = y_p - (w_d + s_d)
        for s_idx in range(15):
            xs0 = 5.0 + s_idx * 5.5
            traces.append(
                TraceSegment(f"{base}_P", "BottomLayer", (xs0, y_p), (xs0 + 5.5, y_p), w_d)
            )
            traces.append(
                TraceSegment(f"{base}_N", "BottomLayer", (xs0, y_n), (xs0 + 5.5, y_n), w_d)
            )

    assert len(traces) == 180

    board = BoardGeometry(
        name="synthetic_poured_perf_board",
        stackup=stackup,
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "VDD_3V3": NetInfo("VDD_3V3", is_power=True),
        },
        polygons=polygons,
        traces=traces,
    )

    index_builds = 0
    index_queries = 0
    solve_calls = 0

    orig_init = ReferenceCopperIndex.__init__
    orig_query = ReferenceCopperIndex.query_intersecting
    orig_solve = xs_field_2d.solve_cross_section

    def _counted_init(self, *args, **kwargs):
        nonlocal index_builds
        index_builds += 1
        return orig_init(self, *args, **kwargs)

    def _counted_query(self, *args, **kwargs):
        nonlocal index_queries
        index_queries += 1
        return orig_query(self, *args, **kwargs)

    def _counted_solve(*args, **kwargs):
        nonlocal solve_calls
        solve_calls += 1
        return orig_solve(*args, **kwargs)

    monkeypatch.setattr(ReferenceCopperIndex, "__init__", _counted_init)
    monkeypatch.setattr(ReferenceCopperIndex, "query_intersecting", _counted_query)
    monkeypatch.setattr(xs_field_2d, "solve_cross_section", _counted_solve)

    report = scan_board_impedance(
        board,
        solver="field_2d",
        auto_detect_stackup=False,
    )

    assert index_builds == 1, f"Expected ReferenceCopperIndex built once, got {index_builds}"
    assert index_queries > 0, "Expected scan_board_impedance to query ReferenceCopperIndex"
    # 180 trace segments share identical quantized cross-sections across repeated segments;
    # solve_cross_section must be deduplicated well below the 180-segment count.
    assert 0 < solve_calls <= 24, (
        f"Expected deduplicated solve_cross_section count <= 24 for 180 segments, got {solve_calls}"
    )
    assert len(report.scanned_nets) == 12
    assert len(report.diff_pair_checks) == 3
    assert len(report.single_ended_checks) == 12
