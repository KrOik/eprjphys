"""Standalone benchmark for 180-trace poured-board 2D-field impedance scanning.

Run after installing the package in editable mode:
    uv run python scripts/benchmark_impedance_field2d.py --samples 5
"""

from __future__ import annotations

import argparse
import math
from time import perf_counter

import numpy as np

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.solvers.impedance import scan_board_impedance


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


def build_poured_180_trace_board() -> BoardGeometry:
    """Build the 180-trace poured 4-layer synthetic board (6 SE nets + 3 diff pairs)."""
    stackup = [
        StackupLayer("TopLayer", 1, "copper", 35e-6),
        StackupLayer("PP1", 2, "dielectric", 0.18e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner1_GND", 3, "copper", 35e-6),
        StackupLayer("Core1", 4, "dielectric", 0.80e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner2_PWR", 5, "copper", 35e-6),
        StackupLayer("PP2", 6, "dielectric", 0.18e-3, "FR4", permittivity=4.2),
        StackupLayer("BottomLayer", 7, "copper", 35e-6),
    ]

    polygons: list[CopperPolygon] = [
        CopperPolygon(
            "GND",
            "Inner1_GND",
            _rect(0.0, 0.0, 100.0, 80.0),
            holes_mm=tuple(
                _octagon_hole(5.0 + 4.0 * ix, 5.0 + 4.0 * iy, 0.25)
                for ix in range(20)
                for iy in range(15)
            ),
        ),
        CopperPolygon("VDD_3V3", "Inner2_PWR", _rect(0.0, 0.0, 100.0, 80.0)),
    ]

    traces: list[TraceSegment] = []

    # 6 single-ended nets on TopLayer x 15 segments = 90 segments, each flanked by coplanar GND pours
    for net_idx in range(6):
        net = f"CLK_{net_idx}"
        y_c = 6.0 + net_idx * 5.5
        w = 0.24 + 0.02 * (net_idx % 3)
        g = 0.18
        half_ch = 0.5 * w + g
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

    return BoardGeometry(
        name="synthetic_poured_perf_board",
        stackup=stackup,
        nets={
            "GND": NetInfo("GND", is_ground=True),
            "VDD_3V3": NetInfo("VDD_3V3", is_power=True),
        },
        polygons=polygons,
        traces=traces,
    )


def distribution(label: str, samples: list[float]) -> None:
    median_ms, p95_ms = np.quantile(samples, [0.5, 0.95]) * 1e3
    print(f"{label} n={len(samples)} median_ms={median_ms:.3f} p95_ms={p95_ms:.3f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=5, help="Number of timed scan runs.")
    parser.add_argument("--warmup", type=int, default=1, help="Number of untimed warmup runs.")
    args = parser.parse_args()

    board = build_poured_180_trace_board()
    for _ in range(max(0, args.warmup)):
        scan_board_impedance(board, solver="field_2d", auto_detect_stackup=False)

    samples: list[float] = []
    report = None
    for _ in range(max(1, args.samples)):
        t0 = perf_counter()
        report = scan_board_impedance(board, solver="field_2d", auto_detect_stackup=False)
        samples.append(perf_counter() - t0)

    assert report is not None
    print(
        f"traces={len(board.traces)} scanned_nets={len(report.scanned_nets)} "
        f"single_ended={len(report.single_ended_checks)} diff_pairs={len(report.diff_pair_checks)}"
    )
    distribution("field_2d impedance scan (180 traces)", samples)


if __name__ == "__main__":
    main()
