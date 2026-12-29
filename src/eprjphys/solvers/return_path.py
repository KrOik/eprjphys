"""Full-board return-path scan with optional local AC evaluation."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace
from typing import Literal

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.solvers.gnd_field_assembly import build_gnd_mesh
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig,
    evaluate_crossings,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    BoardReturnPathReport,
    Point2D,
    ReturnPathCheckResult,
    ReturnPathIssueKind,
    SplitCrossing,
    _is_ground_net,
    adjacent_copper_layers,
    alias_foreign_obstacle_index,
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
    max_field_crossings: int | None = 12,
    field_dx_mm: float = 0.5,
    field_probe: tuple[str, float, float] | None = None,
    merge_radius_mm: float = 3.0,
    return_geometry: BoardReturnPathReport | None = None,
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
    budget = current_performance_budget()
    report = return_geometry if return_geometry is not None else scan_return_geometry(
        board,
        high_speed_nets,
        min_gap_mm=min_gap_mm,
        max_transition_via_dist_mm=max_transition_via_dist_mm,
        require_all_stripline_refs=require_all_stripline_refs,
        transition_metric=transition_metric,
        include_all_non_ground_vias=include_all_non_ground_vias,
        parallel_traces=budget is not None and budget.cpu_threads > 1,
        merge_radius_mm=merge_radius_mm,
    )
    if field_frequency_hz is None or not report.crossings:
        return report
    if max_field_crossings is not None and max_field_crossings <= 0:
        return report
    if max_field_crossings is None:
        targets = report.crossings
    elif budget is not None and max_field_crossings == 12:
        cap = 32 if budget.max_field_crossings is None else budget.max_field_crossings
        if cap <= 0:
            return report
        targets = report.crossings[:cap]
    else:
        targets = report.crossings[:max_field_crossings]
    is_large_board = budget is not None or (
        len(board.traces) + len(board.vias) + len(board.pads) >= 10_000
    )
    if is_large_board:
        gnd = next(
            (c.stitching_net for c in targets if _is_ground_net(c.stitching_net, board)),
            next((p.net for p in board.polygons if _is_ground_net(p.net, board)), None),
        )
        n_layers = len(board.copper_layers())
        if gnd and n_layers > 0:
            target_2d_cells = max(120, 1440 // n_layers)
            bb = board.bounding_box_mm()
            if bb is not None:
                span_x = max(1.0, float(bb[2] - bb[0]))
                span_y = max(1.0, float(bb[3] - bb[1]))
                min_dx = math.sqrt((span_x * span_y) / max(target_2d_cells - 32, 64))
                coarse_dx = round(max(float(field_dx_mm), 2.5, min_dx * 1.15), 3)
            else:
                span_x, span_y = 100.0, 100.0
                coarse_dx = max(float(field_dx_mm), 3.5)
            max_2d_cells = max(
                target_2d_cells * 2,
                int(math.ceil(span_x / coarse_dx + 6) * math.ceil(span_y / coarse_dx + 6)),
            )
            fast_mesh = None
            try:
                raw_gnd_polys = [pg for pg in board.polygons if pg.net == gnd]
                has_planes = len(raw_gnd_polys) >= 2
                if coarse_dx >= 2.5 and has_planes:
                    min_hole_span = coarse_dx * 0.45
                    min_ext_span = coarse_dx * 0.25
                    gnd_polys = []
                    holes_memo: dict[tuple, tuple] = {}
                    for pg in raw_gnd_polys:
                        ext_pts = pg.exterior_mm
                        if len(ext_pts) < 3:
                            continue
                        ex_lo = ex_hi = ext_pts[0][0]
                        ey_lo = ey_hi = ext_pts[0][1]
                        big_ext = False
                        for px_e, py_e in ext_pts[1:]:
                            if px_e < ex_lo:
                                ex_lo = px_e
                            elif px_e > ex_hi:
                                ex_hi = px_e
                            if py_e < ey_lo:
                                ey_lo = py_e
                            elif py_e > ey_hi:
                                ey_hi = py_e
                            if (ex_hi - ex_lo) >= min_ext_span or (
                                ey_hi - ey_lo
                            ) >= min_ext_span:
                                big_ext = True
                                break
                        if not big_ext:
                            continue
                        if not pg.holes_mm:
                            gnd_polys.append(pg)
                            continue
                        hsig = (
                            len(pg.holes_mm),
                            pg.holes_mm[0][0] if pg.holes_mm[0] else None,
                            pg.holes_mm[-1][0] if pg.holes_mm[-1] else None,
                        )
                        macro_tup = holes_memo.get(hsig)
                        if macro_tup is None:
                            macro_holes = []
                            for h_ring in pg.holes_mm:
                                if len(h_ring) < 3:
                                    continue
                                x_lo = x_hi = h_ring[0][0]
                                y_lo = y_hi = h_ring[0][1]
                                keep_h = False
                                for px_h, py_h in h_ring[1:]:
                                    if px_h < x_lo:
                                        x_lo = px_h
                                    elif px_h > x_hi:
                                        x_hi = px_h
                                    if py_h < y_lo:
                                        y_lo = py_h
                                    elif py_h > y_hi:
                                        y_hi = py_h
                                    if (x_hi - x_lo) >= min_hole_span or (
                                        y_hi - y_lo
                                    ) >= min_hole_span:
                                        keep_h = True
                                        break
                                if keep_h:
                                    macro_holes.append(h_ring)
                            macro_tup = tuple(macro_holes)
                            holes_memo[hsig] = macro_tup
                        gnd_polys.append(
                            pg
                            if len(macro_tup) == len(pg.holes_mm)
                            else replace(pg, holes_mm=macro_tup)
                        )
                else:
                    gnd_polys = raw_gnd_polys
                gnd_board = replace(
                    board,
                    components=[],
                    nets={k: v for k, v in board.nets.items() if k == gnd},
                    net_classes=[],
                    keepouts=[],
                    traces=[] if has_planes else [t for t in board.traces if t.net == gnd],
                    vias=[v for v in board.vias if v.net == gnd],
                    pads=[] if has_planes else [p for p in board.pads if p.net == gnd],
                    polygons=gnd_polys,
                )
                disc = BoardDiscretization(
                    gnd_board,
                    dx_mm=coarse_dx,
                    max_grid_cells=max_2d_cells * n_layers,
                    use_cut_cells=False,
                )
                max_3d_cells = max(
                    2400,
                    len(disc.x_coords_mm) * len(disc.y_coords_mm) * n_layers,
                )
                fast_cfg = GndReturnScanConfig(
                    gnd_net=gnd,
                    dx_mm=coarse_dx,
                    max_ac_cells=max_3d_cells,
                    decaps=[],
                    include_decaps=False,
                    include_plane_capacitance=False,
                )
                fast_mesh = build_gnd_mesh(
                    gnd_board, gnd, (), {}, fast_cfg, discretization=disc
                )
            except (ValueError, RuntimeError):
                fast_cfg = GndReturnScanConfig(
                    gnd_net=gnd,
                    dx_mm=coarse_dx,
                    max_ac_cells=2400,
                    decaps=[],
                    include_decaps=False,
                    include_plane_capacitance=False,
                    subtract_foreign_via_antipads=False,
                )
                fast_mesh = None
            eval_board = board
            if fast_mesh is not None and targets:
                cand_pts = [c.suggested_stitching_via_mm for c in targets]
                eval_pours = []
                for pg in raw_gnd_polys:
                    ext_p = pg.exterior_mm
                    if len(ext_p) < 3:
                        continue
                    xs_e = [pt[0] for pt in ext_p]
                    ys_e = [pt[1] for pt in ext_p]
                    ex0, ex1 = min(xs_e) - 0.1, max(xs_e) + 0.1
                    ey0, ey1 = min(ys_e) - 0.1, max(ys_e) + 0.1
                    active_cands = [
                        (cx, cy)
                        for cx, cy in cand_pts
                        if ex0 <= cx <= ex1 and ey0 <= cy <= ey1
                    ]
                    if not active_cands:
                        continue
                    if not pg.holes_mm:
                        eval_pours.append(pg)
                        continue
                    rel_holes = []
                    for h_r in pg.holes_mm:
                        if len(h_r) < 3:
                            continue
                        hx_lo = hx_hi = h_r[0][0]
                        hy_lo = hy_hi = h_r[0][1]
                        for hpx, hpy in h_r[1:]:
                            if hpx < hx_lo:
                                hx_lo = hpx
                            elif hpx > hx_hi:
                                hx_hi = hpx
                            if hpy < hy_lo:
                                hy_lo = hpy
                            elif hpy > hy_hi:
                                hy_hi = hpy
                        if any(
                            hx_lo - 0.05 <= cx <= hx_hi + 0.05
                            and hy_lo - 0.05 <= cy <= hy_hi + 0.05
                            for cx, cy in active_cands
                        ):
                            rel_holes.append(h_r)
                    eval_pours.append(
                        pg
                        if len(rel_holes) == len(pg.holes_mm)
                        else replace(pg, holes_mm=tuple(rel_holes))
                    )
                eval_board = replace(board, polygons=eval_pours)
                alias_foreign_obstacle_index(board, eval_board)
            fields = evaluate_crossings(
                eval_board,
                targets,
                field_frequency_hz,
                dx_mm=coarse_dx,
                probe=field_probe,
                cfg=fast_cfg,
                mesh=fast_mesh,
                gnd=gnd,
            )
        else:
            fields = evaluate_crossings(
                board, targets, field_frequency_hz, dx_mm=field_dx_mm, probe=field_probe
            )
    else:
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
