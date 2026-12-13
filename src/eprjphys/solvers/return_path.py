"""Full-board return-path scan with optional local AC evaluation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from eprjphys.core.ir import BoardGeometry
from eprjphys.solvers.gnd_return import evaluate_crossings
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    BoardReturnPathReport,
    Point2D,
    ReturnPathCheckResult,
    ReturnPathIssueKind,
    SplitCrossing,
    adjacent_copper_layers,
    check_trace_return_path,
    is_high_speed_net,
    scan_return_geometry,
)

__all__ = [
    "BoardReturnPathCrossing",
    "BoardReturnPathReport",
    "ReturnPathCheckResult",
    "ReturnPathIssueKind",
    "SplitCrossing",
    "Point2D",
    "adjacent_copper_layers",
    "check_trace_return_path",
    "is_high_speed_net",
    "scan_board_return_paths",
]


def scan_board_return_paths(
    board: BoardGeometry,
    high_speed_nets: Sequence[str] | None = None,
    *,
    min_gap_mm: float = 0.05,
    max_transition_via_dist_mm: float = 2.5,
    require_all_stripline_refs: bool = False,
    transition_metric: Literal["geodesic", "euclidean"] = "geodesic",
    include_all_non_ground_vias: bool = False,
    field_frequency_hz: float | None = 100e6,
    max_field_crossings: int = 12,
    field_dx_mm: float = 0.5,
    field_probe: tuple[str, float, float] | None = None,
) -> BoardReturnPathReport:
    """Scan all high-speed traces and signal vias on `board` for return-path discontinuities.

    - Auto-detects high-speed/differential/clock nets when `high_speed_nets` is None.
    - Uses `board.copper_layers()` stackup order (1 adjacent plane for microstrip,
      both adjacent planes for stripline).
    - Preserves `CopperPolygon.holes_mm` (antipads/voids) and checks full trace width
      footprint (`buffer(w/2)`).
    - Distinguishes `SPLIT_CROSSING`, `ANTIPAD_VOID`, and `LAYER_TRANSITION` (signal via
      missing a nearby reference stitching via).
    - Returns crossings ranked by descending `severity_score`.
    - Solve the top local image ports at field_frequency_hz. Pass None for geometry only.
    """
    report = scan_return_geometry(
        board,
        high_speed_nets,
        min_gap_mm=min_gap_mm,
        max_transition_via_dist_mm=max_transition_via_dist_mm,
        require_all_stripline_refs=require_all_stripline_refs,
        transition_metric=transition_metric,
        include_all_non_ground_vias=include_all_non_ground_vias,
    )
    if field_frequency_hz is None or not report.crossings or max_field_crossings <= 0:
        return report
    targets = report.crossings[:max_field_crossings]
    fields = evaluate_crossings(
        board, targets, field_frequency_hz, dx_mm=field_dx_mm, probe=field_probe
    )
    report.crossings[: len(targets)] = [
        replace(c, field_result=result) for c, result in zip(targets, fields, strict=True)
    ]
    report.layer_transitions = [
        c for c in report.crossings if c.kind == ReturnPathIssueKind.LAYER_TRANSITION
    ]
    return report
