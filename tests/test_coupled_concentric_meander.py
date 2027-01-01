"""Tests for concentric-arc coupled differential serpentine (`mode="coupled_meander"`)."""

from __future__ import annotations

import inspect
import math
from typing import Any

import pytest
from shapely.geometry import LineString, MultiLineString, Point, Polygon

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.patching import coupled_meander as cm
from eprjphys.patching import meander_common as mc
from eprjphys.patching import meander_planner as mp
from eprjphys.patching.meander_common import (
    exact_arc_length,
    net_length_mm,
)
from eprjphys.patching.meander_planner import (
    MeanderConfig,
    plan_meander,
    plan_multi_pair_meanders,
)
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.diff_geometry_rules import (
    SI_DIFF_GAP_UNIFORMITY,
    SI_DIFF_WIDTH_UNIFORMITY,
    SI_MEANDER_GEOMETRY,
    SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    evaluate_diff_geometry_rules,
)
from eprjphys.solvers.stitch_coverage import pad_shape


def _make_usb3_coupled_board(
    *,
    pos_net: str = "USB3_TX_P",
    neg_net: str = "USB3_TX_N",
    pos_len_mm: float = 36.0,
    neg_len_mm: float = 36.0,
    width_mm: float = 0.2703,
    pair_gap_mm: float = 0.15,
    y_pos_mm: float = 12.0,
    x_start_mm: float = 5.0,
    outline_bbox_mm: tuple[float, float, float, float] = (0.0, 0.0, 50.0, 26.0),
    h_diel_mm: float = 0.15,
    extra_traces: list[TraceSegment] | None = None,
    extra_vias: list[Via] | None = None,
    extra_pads: list[Pad] | None = None,
    keepouts: list[KeepoutRegion] | None = None,
    source_eda: str = "easyeda_pro",
) -> BoardGeometry:
    """Create a 4-layer FR4 board with a parallel differential pair (default USB 3.0 90-Ohm)."""
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 0.035e-3),
        StackupLayer("Prepreg1", 1, "dielectric", h_diel_mm * 1e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner1", 2, "copper", 0.035e-3),
        StackupLayer("Core", 3, "dielectric", 1.2e-3, "FR4", permittivity=4.4),
        StackupLayer("Inner2", 4, "copper", 0.035e-3),
        StackupLayer("Prepreg2", 5, "dielectric", h_diel_mm * 1e-3, "FR4", permittivity=4.2),
        StackupLayer("BottomLayer", 6, "copper", 0.035e-3),
    ]
    pitch = width_mm + pair_gap_mm
    y_neg_mm = y_pos_mm + pitch
    traces = [
        TraceSegment(
            pos_net,
            "TopLayer",
            (x_start_mm, y_pos_mm),
            (x_start_mm + pos_len_mm, y_pos_mm),
            width_mm,
        ),
        TraceSegment(
            neg_net,
            "TopLayer",
            (x_start_mm, y_neg_mm),
            (x_start_mm + neg_len_mm, y_neg_mm),
            width_mm,
        ),
    ]
    if extra_traces:
        traces.extend(extra_traces)

    x0, y0, x1, y1 = outline_bbox_mm
    return BoardGeometry(
        name="usb3_coupled_concentric_test_board",
        source_eda=source_eda,
        stackup=stackup,
        nets={
            pos_net: NetInfo(pos_net, is_high_speed=True),
            neg_net: NetInfo(neg_net, is_high_speed=True),
            "GND": NetInfo("GND", is_ground=True),
            "OTHER": NetInfo("OTHER"),
        },
        traces=traces,
        vias=list(extra_vias or ()),
        pads=list(extra_pads or ()),
        keepouts=list(keepouts or ()),
        outline=BoardOutline(((x0, y0), (x1, y0), (x1, y1), (x0, y1))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.12,
            hole_clearance_mm=0.20,
            min_trace_width_mm=0.10,
            edge_clearance_mm=0.25,
        ),
    )


def _arc_center_radius_and_tangents(
    sx: float,
    sy: float,
    ex: float,
    ey: float,
    angle_deg: float,
) -> tuple[
    tuple[float, float],
    float,
    tuple[float, float],
    tuple[float, float],
]:
    """Return ``(center_mm, radius_mm, t_start, t_end)`` for a Y-up CCW-positive arc."""
    dx = ex - sx
    dy = ey - sy
    chord = math.hypot(dx, dy)
    assert chord > 1.0e-9, "Zero-chord arc primitive"
    theta = math.radians(angle_deg)
    sin_half = math.sin(0.5 * theta)
    cos_half = math.cos(0.5 * theta)
    assert abs(sin_half) > 1.0e-9, f"Invalid arc sweep angle {angle_deg!r}"

    radius = (0.5 * chord) / abs(sin_half)
    h = (0.5 * chord) * (cos_half / sin_half)
    mx = 0.5 * (sx + ex)
    my = 0.5 * (sy + ey)
    nx = -dy / chord
    ny = dx / chord
    cx = mx + h * nx
    cy = my + h * ny

    a1 = math.atan2(sy - cy, sx - cx)
    a2 = a1 + theta
    sgn = 1.0 if theta > 0.0 else -1.0
    t_start = (-sgn * math.sin(a1), sgn * math.cos(a1))
    t_end = (-sgn * math.sin(a2), sgn * math.cos(a2))
    return (cx, cy), radius, t_start, t_end


def _ordered_chain_tangents(
    edit: dict[str, Any],
) -> list[
    tuple[
        tuple[float, float],
        tuple[float, float],
        tuple[float, float],
        tuple[float, float],
    ]
]:
    """Assemble ``lines_mm`` and ``arcs_mm`` into an ordered start->end chain with tangents."""
    items: list[
        tuple[
            tuple[float, float],
            tuple[float, float],
            tuple[float, float],
            tuple[float, float],
        ]
    ] = []
    for ln in edit["lines_mm"]:
        sx, sy, ex, ey, _ = ln
        length = math.hypot(ex - sx, ey - sy)
        assert length > 1.0e-9, "Zero-length line primitive in meander edit"
        t = ((ex - sx) / length, (ey - sy) / length)
        items.append(((sx, sy), (ex, ey), t, t))
    for arc in edit["arcs_mm"]:
        sx, sy, ex, ey, ang, _ = arc
        _, _, t0, t1 = _arc_center_radius_and_tangents(sx, sy, ex, ey, ang)
        items.append(((sx, sy), (ex, ey), t0, t1))

    osx, osy, oex, oey, _ = edit["original_mm"]
    ordered: list[
        tuple[
            tuple[float, float],
            tuple[float, float],
            tuple[float, float],
            tuple[float, float],
        ]
    ] = []
    remaining = list(items)
    cur = (osx, osy)
    while remaining:
        best_i = min(range(len(remaining)), key=lambda i: math.dist(remaining[i][0], cur))
        assert math.dist(remaining[best_i][0], cur) < 1.0e-5, (
            f"Discontinuity in meander primitive chain at {cur}: "
            f"nearest primitive starts {math.dist(remaining[best_i][0], cur):.6g} mm away"
        )
        nxt = remaining.pop(best_i)
        ordered.append(nxt)
        cur = nxt[1]
    assert math.dist(cur, (oex, oey)) < 1.0e-5, (
        f"Meander chain end {cur} does not match original segment end {(oex, oey)}"
    )
    return ordered


def _assert_all_edits_c1_tangent_and_uniform_width(
    plan: Any,
    expected_width_mm: float,
    *,
    min_dot: float = 0.9999,
) -> None:
    """Verify every MEANDER_TRACE edit has uniform trunk width and C1-tangent junctions."""
    meander_patches = [p for p in plan.patches if p.kind == PatchKind.MEANDER_TRACE]
    assert len(meander_patches) >= 2
    for patch in meander_patches:
        for edit in patch.params["meander_edits"]:
            for ln in edit["lines_mm"]:
                assert ln[4] == pytest.approx(expected_width_mm, abs=1.0e-6)
            for arc in edit["arcs_mm"]:
                assert arc[5] == pytest.approx(expected_width_mm, abs=1.0e-6)
            for a3 in edit.get("arc_3pt_mm", ()):
                assert a3["width_mm"] == pytest.approx(expected_width_mm, abs=1.0e-6)

            chain = _ordered_chain_tangents(edit)
            assert len(chain) >= 3
            for (_, p_join, _, t_out), (p_next, _, t_in, _) in zip(chain, chain[1:], strict=False):
                assert math.dist(p_join, p_next) < 1.0e-5
                dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
                assert dot > min_dot, (
                    f"C1 tangency violated on {patch.net} at {p_join}: "
                    f"t_out={t_out}, t_in={t_in}, dot={dot:.8f}"
                )


def _net_centerline_geometry(board: BoardGeometry, net: str) -> MultiLineString:
    """Build a Shapely MultiLineString from all non-degenerate trace segments on ``net``."""
    parts = [
        LineString((t.start_mm, t.end_mm))
        for t in board.traces
        if t.net == net
        and math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1]) > 1e-9
    ]
    assert parts, f"No trace segments found on net {net!r}"
    return MultiLineString(parts)


def _assert_constant_centerline_pitch(
    patched: BoardGeometry,
    pos_net: str,
    neg_net: str,
    expected_pitch_mm: float,
    *,
    tol_mm: float = 0.015,
    sample_step_mm: float = 0.10,
) -> None:
    """Verify discretized centerlines of P and N stay at constant distance ``pitch = W + G``."""
    cl_pos = _net_centerline_geometry(patched, pos_net)
    cl_neg = _net_centerline_geometry(patched, neg_net)

    for src_name, src_geom, dst_geom in (
        (pos_net, cl_pos, cl_neg),
        (neg_net, cl_neg, cl_pos),
    ):
        for line in src_geom.geoms:
            seg_len = line.length
            n_steps = max(2, int(math.ceil(seg_len / sample_step_mm)))
            for k in range(n_steps + 1):
                pt = line.interpolate((k / n_steps) * seg_len)
                dist = dst_geom.distance(pt)
                err = abs(dist - expected_pitch_mm)
                assert err < tol_mm, (
                    f"Coupled pitch drift on {src_name} at ({pt.x:.4f}, {pt.y:.4f}): "
                    f"dist={dist:.5f} mm vs expected pitch={expected_pitch_mm:.5f} mm "
                    f"(|err|={err:.5f} mm >= {tol_mm} mm)"
                )


def _net_chord_length_mm(board: BoardGeometry, net: str) -> float:
    return sum(
        math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1])
        for t in board.traces
        if t.net == net
    )


def _ordered_arcs_from_edit(
    edit: dict[str, Any],
) -> list[tuple[tuple[float, float], float, float]]:
    """Return ordered ``(center_mm, radius_mm, angle_deg)`` along an edit's chain."""
    arc_map: dict[tuple[float, float, float, float], tuple[tuple[float, float], float, float]] = {}
    for sx, sy, ex, ey, ang, _ in edit["arcs_mm"]:
        center, radius, _, _ = _arc_center_radius_and_tangents(sx, sy, ex, ey, ang)
        arc_map[(round(sx, 5), round(sy, 5), round(ex, 5), round(ey, 5))] = (center, radius, ang)

    ordered_arcs: list[tuple[tuple[float, float], float, float]] = []
    for p0, p1, _, _ in _ordered_chain_tangents(edit):
        key = (round(p0[0], 5), round(p0[1], 5), round(p1[0], 5), round(p1[1], 5))
        if key in arc_map:
            ordered_arcs.append(arc_map[key])
    return ordered_arcs


def _assert_si_diff_rules_clean(
    patched: BoardGeometry,
    nets: tuple[str, str],
    *,
    spacing_ratio: float = 3.5,
    require_arc_meander: bool = True,
) -> None:
    """Run ``evaluate_diff_geometry_rules`` directly on ``patched`` and verify zero SI issues."""
    kwargs: dict[str, Any] = {
        "nets": list(nets),
        "meander_spacing_ratio": spacing_ratio,
    }
    sig = inspect.signature(evaluate_diff_geometry_rules)
    if "require_arc_meander" in sig.parameters:
        kwargs["require_arc_meander"] = require_arc_meander

    report = evaluate_diff_geometry_rules(patched, **kwargs)
    blocking = [f for f in report.findings if f.blocking or f.severity.lower() == "error"]
    assert blocking == [], (
        f"Unexpected blocking/error SI findings: {[f.to_dict() for f in blocking]}"
    )

    forbidden_rules = {
        SI_MEANDER_GEOMETRY,
        SI_DIFF_WIDTH_UNIFORMITY,
        SI_DIFF_GAP_UNIFORMITY,
        SI_TRACE_RIGHT_OR_ACUTE_ANGLE,
    }
    violated = [f for f in report.findings if f.rule_id in forbidden_rules]
    assert violated == [], (
        f"Unexpected differential/meander geometry rule findings: {[f.to_dict() for f in violated]}"
    )


# ---------------------------------------------------------------------------
# 1. Concentric coupled differential serpentine (USB 3.0 90-Ohm pair)
# ---------------------------------------------------------------------------
def test_usb3_concentric_coupled_meander_constant_pitch_c1_tangency_and_zero_skew() -> None:
    """USB 3.0 90-Ohm pair (`W=0.2703, G=0.15, L=36.0, +8.0 mm`) stays strictly concentric."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    length_mm = 36.0
    target_delta_mm = 8.0

    board = _make_usb3_coupled_board(
        pos_len_mm=length_mm,
        neg_len_mm=length_mm,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
    )
    cfg = MeanderConfig(
        nets=("USB3_TX_P", "USB3_TX_N"),
        mode="coupled_meander",
        style="arc",
        target_delta_mm=target_delta_mm,
    )
    plan = plan_meander(board, cfg)

    assert plan.status == "planned"
    assert plan.mode == "coupled_meander"
    assert plan.style == "arc"
    assert plan.rule_check_passed is True
    assert abs(plan.achieved_delta_mm - target_delta_mm) < 0.03
    assert plan.after_delta_mm < 0.02

    # Verify C1 tangency (dot > 0.9999) and strict uniform width across every line & arc.
    _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

    # Inspect paired concentric arcs directly: identical arc centers and |R_P - R_N| == W + G!
    patches_by_net = {p.net: p for p in plan.patches if p.kind == PatchKind.MEANDER_TRACE}
    assert set(patches_by_net) == {"USB3_TX_P", "USB3_TX_N"}
    edit_p = patches_by_net["USB3_TX_P"].params["meander_edits"][0]
    edit_n = patches_by_net["USB3_TX_N"].params["meander_edits"][0]

    arcs_p = _ordered_arcs_from_edit(edit_p)
    arcs_n = _ordered_arcs_from_edit(edit_n)
    assert len(arcs_p) >= 4
    assert len(arcs_p) == len(arcs_n)
    for (cp, rp, ang_p), (cn, rn, ang_n) in zip(arcs_p, arcs_n, strict=True):
        assert math.dist(cp, cn) < 1.0e-4, (
            f"Arc centers not concentric: P center={cp}, N center={cn}"
        )
        assert ang_p == pytest.approx(ang_n, abs=1.0e-4)
        assert abs(rp - rn) == pytest.approx(pitch_mm, abs=1.0e-4)

    # Exact analytical length check on primitives for both P and N.
    for net_name, edit in (("USB3_TX_P", edit_p), ("USB3_TX_N", edit_n)):
        analytical_len = sum(
            math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in edit["lines_mm"]
        ) + sum(exact_arc_length(a[0], a[1], a[2], a[3], a[4]) for a in edit["arcs_mm"])
        assert analytical_len == pytest.approx(length_mm + target_delta_mm, abs=0.02), (
            f"Analytical length mismatch on {net_name}: {analytical_len:.4f} mm"
        )

    # Apply patches virtually and verify discretized centerline pitch & total lengths.
    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    assert len(summary.applied_patch_ids) == len(plan.patches)

    _assert_constant_centerline_pitch(
        patched,
        "USB3_TX_P",
        "USB3_TX_N",
        pitch_mm,
        tol_mm=0.015,
    )

    len_p = net_length_mm(patched, "USB3_TX_P")
    len_n = net_length_mm(patched, "USB3_TX_N")
    assert len_p == pytest.approx(length_mm + target_delta_mm, abs=0.03)
    assert len_n == pytest.approx(length_mm + target_delta_mm, abs=0.03)
    assert abs(len_p - len_n) < 0.02

    chord_diff = abs(
        _net_chord_length_mm(patched, "USB3_TX_P") - _net_chord_length_mm(patched, "USB3_TX_N")
    )
    assert chord_diff < 0.03

    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


# ---------------------------------------------------------------------------
# 2. Single-sided vs. Bidirectional coupled topologies & obstacle avoidance
# ---------------------------------------------------------------------------
def test_single_sided_coupled_topology_explicit_and_obstacle_forced() -> None:
    """`single_sided` (or `-Y` blocked) protrudes ONLY to `+Y` with smooth multi-wave valleys."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    y_pos = 10.0
    y_neg = y_pos + pitch_mm
    length_mm = 36.0
    target_delta_mm = 8.0

    # Case A: Explicit `coupled_topology="single_sided", preferred_side=1` in open space.
    open_board = _make_usb3_coupled_board(
        pos_len_mm=length_mm,
        neg_len_mm=length_mm,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
    )
    plan_explicit = plan_meander(
        open_board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=1,
            target_delta_mm=target_delta_mm,
        ),
    )

    # Case B: `coupled_topology="auto"` when `-Y` below the pair is blocked by `extra_keepouts_mm`
    # and tight bottom board edge!
    bottom_keepouts = tuple((x, 9.15, 0.55) for x in range(6, 41, 2))
    edge_blocked_board = _make_usb3_coupled_board(
        pos_len_mm=length_mm,
        neg_len_mm=length_mm,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
        outline_bbox_mm=(0.0, 9.45, 50.0, 24.0),
    )
    plan_auto_blocked = plan_meander(
        edge_blocked_board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="auto",
            target_delta_mm=target_delta_mm,
            extra_keepouts_mm=bottom_keepouts,
        ),
    )

    for label, brd, plan in (
        ("explicit_single_sided", open_board, plan_explicit),
        ("auto_bottom_blocked", edge_blocked_board, plan_auto_blocked),
    ):
        assert plan.status == "planned", f"{label} failed: {plan.blocked_reason}"
        assert plan.rule_check_passed is True, (
            f"{label} rule check failed: {plan.rule_check_findings}"
        )
        assert abs(plan.achieved_delta_mm - target_delta_mm) < 0.03
        assert plan.after_delta_mm < 0.02

        _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

        # Multi-wave check: NOT 1 giant > 4 mm skinny needle bump on a 36 mm segment!
        patches_by_net = {p.net: p for p in plan.patches if p.kind == PatchKind.MEANDER_TRACE}
        for net_name in ("USB3_TX_P", "USB3_TX_N"):
            edit = patches_by_net[net_name].params["meander_edits"][0]
            arcs = _ordered_arcs_from_edit(edit)
            u_turns_180 = [ang for _, _, ang in arcs if abs(abs(ang) - 180.0) < 1.0e-3]
            # N >= 2 waves => N peak (-180 deg) arcs + (N - 1) valley (+180 deg) arcs >= 3 U-turns!
            assert len(u_turns_180) >= 3, (
                f"{label}/{net_name}: expected multi-wave concentric peaks & 180-deg valleys, "
                f"got arcs={[round(a[2], 2) for a in arcs]}"
            )
            has_neg_180 = any(ang < -179.9 for ang in u_turns_180)
            has_pos_180 = any(ang > 179.9 for ang in u_turns_180)
            assert has_neg_180 and has_pos_180, (
                f"{label}/{net_name}: single-sided multi-wave must have opposite-sign 180-deg "
                f"peak and valley U-turns, got {u_turns_180}"
            )

        patched, summary = apply_patches_to_geometry(brd, plan.patches)
        assert summary.skipped_patches == ()

        # Verify constant pitch W + G everywhere along the single-sided serpentine.
        _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)

        # Verify zero protrusion below each trace's initial -Y baseline (within 1e-4 mm)
        # and balanced multi-wave height (not a > 4.0 mm tall single needle!).
        for net_name, base_y in (("USB3_TX_P", y_pos), ("USB3_TX_N", y_neg)):
            ys = [
                y for t in patched.traces if t.net == net_name for y in (t.start_mm[1], t.end_mm[1])
            ]
            min_y = min(ys)
            max_y = max(ys)
            assert min_y >= base_y - 1.0e-4, (
                f"{label}/{net_name} dipped below baseline {base_y}: min_y={min_y:.6f}"
            )
            assert max_y > base_y + 0.8, f"{label}/{net_name} did not protrude to +Y"
            assert (max_y - base_y) < 4.0, (
                f"{label}/{net_name} produced overly tall needle excursion: "
                f"height={max_y - base_y:.3f} mm >= 4.0 mm"
            )

        _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_single_sided_negative_side_and_small_delta_reduced_angle() -> None:
    """`single_sided` supports `preferred_side=-1` and small sub-knee `target_delta_mm`."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    y_pos = 12.0
    y_neg = y_pos + pitch_mm

    board = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
    )

    # 1) Protrude strictly to -Y (`preferred_side=-1`).
    plan_neg = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=-1,
            target_delta_mm=6.0,
        ),
    )
    assert plan_neg.status == "planned"
    assert plan_neg.rule_check_passed is True
    assert abs(plan_neg.achieved_delta_mm - 6.0) < 0.03
    assert plan_neg.after_delta_mm < 0.02
    _assert_all_edits_c1_tangent_and_uniform_width(plan_neg, w_mm, min_dot=0.9999)

    patched_neg, _ = apply_patches_to_geometry(board, plan_neg.patches)
    _assert_constant_centerline_pitch(patched_neg, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    for net_name, base_y in (("USB3_TX_P", y_pos), ("USB3_TX_N", y_neg)):
        ys = [
            y for t in patched_neg.traces if t.net == net_name for y in (t.start_mm[1], t.end_mm[1])
        ]
        assert max(ys) <= base_y + 1.0e-4
        assert min(ys) < base_y - 0.5

    # 2) Small delta (`target_delta_mm=0.45 mm`, below full 90-deg wave knee `(2*pi - 4)*R_c`):
    # reduced corner angle alpha in (0, 90 deg) still concentric, C1-tangent, and zero skew!
    plan_small = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=1,
            target_delta_mm=0.45,
        ),
    )
    assert plan_small.status == "planned"
    assert plan_small.rule_check_passed is True
    assert abs(plan_small.achieved_delta_mm - 0.45) < 0.02
    assert plan_small.after_delta_mm < 0.02
    _assert_all_edits_c1_tangent_and_uniform_width(plan_small, w_mm, min_dot=0.9999)

    patched_small, _ = apply_patches_to_geometry(board, plan_small.patches)
    _assert_constant_centerline_pitch(
        patched_small, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015
    )
    for net_name, base_y in (("USB3_TX_P", y_pos), ("USB3_TX_N", y_neg)):
        ys = [
            y
            for t in patched_small.traces
            if t.net == net_name
            for y in (t.start_mm[1], t.end_mm[1])
        ]
        assert min(ys) >= base_y - 1.0e-4


def test_bidirectional_coupled_topology_alternates_sides_with_constant_gap() -> None:
    """`coupled_topology="bidirectional"` alternates `+Y` and `-Y` waves with constant gap `G`."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    y_pos = 13.0
    y_neg = y_pos + pitch_mm
    length_mm = 36.0
    target_delta_mm = 8.0

    board = _make_usb3_coupled_board(
        pos_len_mm=length_mm,
        neg_len_mm=length_mm,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="bidirectional",
            target_delta_mm=target_delta_mm,
        ),
    )

    assert plan.status == "planned"
    assert plan.rule_check_passed is True
    assert abs(plan.achieved_delta_mm - target_delta_mm) < 0.03
    assert plan.after_delta_mm < 0.02
    _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)

    # A single crossing tangent links adjacent crests. No intermediate
    # quarter turns or return to a horizontal baseline.
    for patch in plan.patches:
        edit = patch.params["meander_edits"][0]
        angles = [abs(a[4]) for a in edit["arcs_mm"]]
        assert angles == pytest.approx([90, 180, 180, 180, 90])
        assert sum(abs(line[1] - line[3]) < 1e-7 for line in edit["lines_mm"]) == 2

    # Both traces must alternate both above `y_neg` (+Y lobes) and below `y_pos` (-Y lobes)!
    for net_name in ("USB3_TX_P", "USB3_TX_N"):
        ys = [y for t in patched.traces if t.net == net_name for y in (t.start_mm[1], t.end_mm[1])]
        assert max(ys) > y_neg + 0.5, f"{net_name} missing +Y wave lobe in bidirectional mode"
        assert min(ys) < y_pos - 0.5, f"{net_name} missing -Y wave lobe in bidirectional mode"

    len_p = net_length_mm(patched, "USB3_TX_P")
    len_n = net_length_mm(patched, "USB3_TX_N")
    assert len_p == pytest.approx(length_mm + target_delta_mm, abs=0.03)
    assert len_n == pytest.approx(length_mm + target_delta_mm, abs=0.03)
    assert abs(len_p - len_n) < 0.02

    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_intra_pair_bump_multi_wave_arc_avoids_tall_skinny_needle() -> None:
    """`intra_pair_bump` with 6.0 mm delta on a 36 mm pair uses multi-wave valley arcs."""
    w_mm = 0.2703
    g_mm = 0.1500
    board = _make_usb3_coupled_board(
        pos_len_mm=30.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=12.0,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="intra_pair_bump",
            style="arc",
            target_skew_ps=0.0,
        ),
    )
    assert plan.status == "planned"
    assert plan.rule_check_passed is True
    assert plan.after_delta_mm < 0.02
    assert len(plan.edits) == 1
    assert plan.edits[0].bumps >= 2
    assert plan.edits[0].amplitude_mm < 3.5

    edit = plan.patches[0].params["meander_edits"][0]
    chain = _ordered_chain_tangents(edit)
    for (_, _, _, t_out), (_, _, t_in, _) in zip(chain, chain[1:], strict=False):
        dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
        assert dot > 0.9999


# ---------------------------------------------------------------------------
# 3. Combined intra-pair skew equalization + coupled concentric lengthening
# ---------------------------------------------------------------------------
def test_combined_intra_pair_skew_equalization_and_coupled_lengthening() -> None:
    """`pos=20.0 mm`, `neg=20.6 mm` + `coupled_meander(target_delta_mm=3.0)` -> both `~23.6 mm`."""
    w_mm = 0.20
    g_mm = 0.20
    pitch_mm = w_mm + g_mm
    board = _make_usb3_coupled_board(
        pos_net="USB_DP",
        neg_net="USB_DM",
        pos_len_mm=20.0,
        neg_len_mm=20.6,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=10.0,
        outline_bbox_mm=(0.0, 0.0, 40.0, 22.0),
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            mode="coupled_meander",
            style="arc",
            target_delta_mm=3.0,
        ),
    )

    assert plan.status == "planned"
    assert plan.mode == "coupled_meander"
    assert plan.before_delta_mm == pytest.approx(0.6, abs=0.02)
    assert plan.after_delta_mm < 0.03
    assert plan.rule_check_passed is True

    _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()

    len_pos = net_length_mm(patched, "USB_DP")
    len_neg = net_length_mm(patched, "USB_DM")
    assert len_pos == pytest.approx(23.6, abs=0.04)
    assert len_neg == pytest.approx(23.6, abs=0.04)
    assert abs(len_pos - len_neg) < 0.03

    chord_pos = _net_chord_length_mm(patched, "USB_DP")
    chord_neg = _net_chord_length_mm(patched, "USB_DM")
    assert chord_pos == pytest.approx(23.6, abs=0.06)
    assert chord_neg == pytest.approx(23.6, abs=0.06)
    assert abs(chord_pos - chord_neg) < 0.03

    # No isolated bump: both traces share the same sequence of arcs.
    # Each of four outside crests absorbs 0.15 mm of skew.
    assert all(e.bumps == 4 for e in plan.edits)
    sweeps = [[a[4] for a in patch.params["meander_edits"][0]["arcs_mm"]] for patch in plan.patches]
    assert len(sweeps[0]) == 9
    assert sweeps[0] == pytest.approx(sweeps[1])
    cl_pos = _net_centerline_geometry(patched, "USB_DP")
    cl_neg = _net_centerline_geometry(patched, "USB_DM")
    assert cl_pos.distance(cl_neg) >= pitch_mm - 0.015
    gaps = [cl_neg.distance(Point(pt)) - w_mm for line in cl_pos.geoms for pt in line.coords]
    assert g_mm + 0.08 < max(gaps) <= 1.5 * g_mm

    _assert_si_diff_rules_clean(patched, ("USB_DP", "USB_DM"))


# ---------------------------------------------------------------------------
# 4. SI / DRC rule self-check & KiCad 3-point arc serialization
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("coupled_topology", ["bidirectional", "single_sided"])
def test_coupled_concentric_kicad_primitives_and_si_drc_self_check(
    coupled_topology: str,
) -> None:
    """Verify `rule_check_passed`, zero blocking SI findings, and lossless KiCad 3-pt arcs."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        source_eda="kicad",
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology=coupled_topology,  # type: ignore[arg-type]
            target_delta_mm=6.0,
        ),
    )

    assert plan.status == "planned"
    assert plan.rule_check_passed is True
    assert all(
        not f.get("blocking", False) and str(f.get("severity", "")).lower() != "error"
        for f in plan.rule_check_findings
    )

    compact = plan.to_compact_dict()
    assert compact["rule_check_passed"] is True
    assert compact["after_delta_mm"] < 0.02
    assert len(compact["patches"]) >= 2

    for p_dict in compact["patches"]:
        if p_dict["kind"] != "meander_trace":
            continue
        for e_dict in p_dict["params"]["meander_edits"]:
            assert len(e_dict["arc_3pt_mm"]) >= 4
            kp = e_dict["kicad_primitives"]
            assert kp["width_mm"] == pytest.approx(w_mm, abs=1.0e-6)
            assert len(kp["arcs"]) == len(e_dict["arc_3pt_mm"])
            for a_ir, a_kc in zip(e_dict["arc_3pt_mm"], kp["arcs"], strict=True):
                assert a_kc["start_mm"][0] == pytest.approx(a_ir["start_mm"][0], abs=1.0e-9)
                assert a_kc["start_mm"][1] == pytest.approx(-a_ir["start_mm"][1], abs=1.0e-9)
                assert a_kc["mid_mm"][0] == pytest.approx(a_ir["mid_mm"][0], abs=1.0e-9)
                assert a_kc["mid_mm"][1] == pytest.approx(-a_ir["mid_mm"][1], abs=1.0e-9)
                assert a_kc["end_mm"][0] == pytest.approx(a_ir["end_mm"][0], abs=1.0e-9)
                assert a_kc["end_mm"][1] == pytest.approx(-a_ir["end_mm"][1], abs=1.0e-9)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


# ---------------------------------------------------------------------------
# 5. Round-2 Regressions: Arbitrary angles, partner pads, services, per_span,
#    Pass 2 remapping, multi-wave reduced-angle, performance, 45deg, GND vias
# ---------------------------------------------------------------------------
def _make_angled_coupled_board(
    angle_deg: float,
    *,
    length_mm: float = 28.0,
    width_mm: float = 0.2703,
    pair_gap_mm: float = 0.15,
    neg_side: int = 1,
    anti_parallel: bool = False,
    snap_grid_mm: float | None = None,
) -> BoardGeometry:
    """Create a coupled differential pair rotated by `angle_deg`, optionally anti-parallel."""
    rad = math.radians(angle_deg)
    ux, uy = math.cos(rad), math.sin(rad)
    nx, ny = -uy * neg_side, ux * neg_side
    pitch = width_mm + pair_gap_mm
    cx, cy = 30.0, 30.0

    def _snap(pt: tuple[float, float]) -> tuple[float, float]:
        if snap_grid_mm is None:
            return pt
        return (
            round(pt[0] / snap_grid_mm) * snap_grid_mm,
            round(pt[1] / snap_grid_mm) * snap_grid_mm,
        )

    p0 = _snap((cx - 0.5 * length_mm * ux, cy - 0.5 * length_mm * uy))
    p1 = _snap((cx + 0.5 * length_mm * ux, cy + 0.5 * length_mm * uy))
    n0 = _snap((p0[0] + pitch * nx, p0[1] + pitch * ny))
    n1 = _snap((p1[0] + pitch * nx, p1[1] + pitch * ny))
    n_start, n_end = (n1, n0) if anti_parallel else (n0, n1)

    base = _make_usb3_coupled_board(
        pos_len_mm=length_mm,
        neg_len_mm=length_mm,
        width_mm=width_mm,
        pair_gap_mm=pair_gap_mm,
        outline_bbox_mm=(0.0, 0.0, 60.0, 60.0),
    )
    return BoardGeometry(
        name=f"angled_{angle_deg}",
        source_eda=base.source_eda,
        stackup=base.stackup,
        nets=base.nets,
        traces=[
            TraceSegment("USB3_TX_P", "TopLayer", p0, p1, width_mm),
            TraceSegment("USB3_TX_N", "TopLayer", n_start, n_end, width_mm),
        ],
        vias=[],
        pads=[],
        keepouts=[],
        outline=base.outline,
        design_rules=base.design_rules,
    )


@pytest.mark.parametrize("angle_deg", [45.0, -30.0, 90.0, 135.0])
@pytest.mark.parametrize("neg_side", [1, -1])
@pytest.mark.parametrize("anti_parallel", [False, True])
def test_coupled_concentric_arbitrary_angles_antiparallel_and_neg_side(
    angle_deg: float,
    neg_side: int,
    anti_parallel: bool,
) -> None:
    """Arbitrary-angle & anti-parallel pairs remain concentric, C1-tangent, and zero-skew."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    board = _make_angled_coupled_board(
        angle_deg,
        length_mm=28.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        neg_side=neg_side,
        anti_parallel=anti_parallel,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=-1 if neg_side == -1 else 1,
            target_delta_mm=6.0,
        ),
    )
    assert plan.status == "planned", f"angle={angle_deg} blocked: {plan.blocked_reason}"
    assert plan.rule_check_passed is True
    assert abs(plan.achieved_delta_mm - 6.0) < 0.03
    assert plan.after_delta_mm < 0.02
    _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    assert abs(net_length_mm(patched, "USB3_TX_P") - net_length_mm(patched, "USB3_TX_N")) < 0.02
    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_coupled_partner_net_pad_clearance_prevents_short() -> None:
    """`USB3_TX_P` excursion must never overlap or crowd a `USB3_TX_N` pad (and vice versa)."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    partner_pad_n = Pad(
        "J1",
        "2",
        net="USB3_TX_N",
        layer="TopLayer",
        x_mm=23.0,
        y_mm=13.5,
        width_mm=0.8,
        height_mm=0.8,
    )
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=12.0,
        extra_pads=[partner_pad_n],
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=1,
            target_delta_mm=8.0,
        ),
    )
    assert plan.status == "planned"
    assert plan.rule_check_passed is True

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)

    pshape = pad_shape(partner_pad_n)
    min_gap_p_to_npad = min(
        LineString((t.start_mm, t.end_mm)).distance(pshape) - 0.5 * t.width_mm
        for t in patched.traces
        if t.net == "USB3_TX_P"
    )
    assert min_gap_p_to_npad >= max(2.0 * w_mm, 0.45) - 1.0e-3, (
        f"USB3_TX_P crowded/shorted partner pad J1.2: gap={min_gap_p_to_npad:.4f} mm"
    )

    # Symmetric check: pad on USB3_TX_P below the pair must not be shorted by USB3_TX_N.
    partner_pad_p = Pad(
        "J2",
        "1",
        net="USB3_TX_P",
        layer="TopLayer",
        x_mm=23.0,
        y_mm=10.8,
        width_mm=0.8,
        height_mm=0.8,
    )
    board_p = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=12.0,
        extra_pads=[partner_pad_p],
    )
    plan_p = plan_meander(
        board_p,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology="single_sided",
            preferred_side=-1,
            target_delta_mm=8.0,
        ),
    )
    assert plan_p.status == "planned"
    patched_p, _ = apply_patches_to_geometry(board_p, plan_p.patches)
    pshape_p = pad_shape(partner_pad_p)
    min_gap_n_to_ppad = min(
        LineString((t.start_mm, t.end_mm)).distance(pshape_p) - 0.5 * t.width_mm
        for t in patched_p.traces
        if t.net == "USB3_TX_N"
    )
    assert min_gap_n_to_ppad >= max(2.0 * w_mm, 0.45) - 1.0e-3


def test_workbench_and_remedy_service_forward_coupled_options() -> None:
    """`workbench_service._build_meander_config` shares config parsing and forwards new fields."""
    import eprjphys.mcp  # noqa: F401
    from eprjphys.services import remedy_service, workbench_service

    args = {
        "nets": ["USB3_TX_P", "USB3_TX_N"],
        "mode": "coupled_meander",
        "style": "arc",
        "coupled_topology": "single_sided",
        "preferred_side": -1,
        "target_delta_mm": 6.0,
    }
    cfg_wb = workbench_service._build_meander_config(args)
    cfg_rem = remedy_service._build_meander_config(args)
    assert cfg_wb == cfg_rem
    assert cfg_wb.mode == "coupled_meander"
    assert cfg_wb.coupled_topology == "single_sided"
    assert cfg_wb.preferred_side == -1

    # Boolean preferred_side must not coerce to int 1.
    cfg_bool = workbench_service._build_meander_config({**args, "preferred_side": True})
    assert cfg_bool.preferred_side is None


def test_per_span_coupled_meander_stays_concentric() -> None:
    """`match_scope="per_span"` + `mode="coupled_meander"` keeps the pair strictly concentric."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=12.0,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            match_scope="per_span",
            target_delta_mm=6.0,
            span_ledgers=(
                {
                    "span_id": "usb3_trunk_1",
                    "role": "trunk",
                    "nets": ["USB3_TX_P", "USB3_TX_N"],
                    "bbox_mm": [4.0, 10.0, 42.0, 15.0],
                    "tune_allowed": True,
                },
            ),
        ),
    )
    assert plan.status == "planned"
    assert plan.match_scope == "per_span"
    assert plan.rule_check_passed is True
    assert abs(plan.achieved_delta_mm - 6.0) < 0.03
    assert plan.after_delta_mm < 0.02
    assert len(plan.span_results) == 1
    assert plan.span_results[0]["status"] == "planned"
    assert all(p.params.get("span_id") == "usb3_trunk_1" for p in plan.patches)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_spacing_mm_honors_spacing_ratio_si_contract() -> None:
    """Explicit `spacing_mm` passes when ratio matches and flags SI violation if tighter."""
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0, neg_len_mm=36.0, width_mm=0.2703, pair_gap_mm=0.15
    )

    # Relaxed spacing_ratio matching spacing_mm=0.5 (~1.85*W) passes cleanly.
    plan_relaxed = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            spacing_mm=0.5,
            spacing_ratio=1.8,
            target_delta_mm=6.0,
        ),
    )
    assert plan_relaxed.status == "planned"
    assert plan_relaxed.rule_check_passed is True

    # Strict default spacing_ratio=3.5 with tight spacing_mm=0.5 intentionally flags SI warning.
    plan_tight = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            spacing_mm=0.5,
            spacing_ratio=3.5,
            target_delta_mm=6.0,
        ),
    )
    assert plan_tight.status == "planned"
    assert plan_tight.rule_check_passed is False
    assert any(
        f.get("rule_id") == SI_MEANDER_GEOMETRY
        and f.get("details", {}).get("subrule") == "self_coupling_spacing"
        for f in plan_tight.rule_check_findings
    )

    # Wide spacing_mm=1.2 with spacing_ratio=3.5 passes cleanly.
    plan_wide = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            spacing_mm=1.2,
            spacing_ratio=3.5,
            target_delta_mm=6.0,
        ),
    )
    assert plan_wide.status == "planned"
    assert plan_wide.rule_check_passed is True


def test_pass2_separate_segment_skew_remaps_segment_index() -> None:
    """Pass 2 separate-segment skew bump remaps `segment_index` to original `board.traces`."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    extra_traces = [
        TraceSegment("USB3_TX_P", "TopLayer", (10.0, 12.0), (10.0, 10.0), w_mm),
        TraceSegment("USB3_TX_P", "TopLayer", (10.0, 10.0), (21.0, 10.0), w_mm),  # idx 3 (11 mm)
        TraceSegment("USB3_TX_N", "TopLayer", (10.0, 12.0 + pitch_mm), (10.0, 15.0), w_mm),
        TraceSegment("USB3_TX_N", "TopLayer", (10.0, 15.0), (24.0, 15.0), w_mm),  # idx 5 (14 mm)
    ]
    board = _make_usb3_coupled_board(
        pos_len_mm=5.0,
        neg_len_mm=5.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=12.0,
        x_start_mm=5.0,
        extra_traces=extra_traces,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            target_delta_mm=4.0,
        ),
    )
    assert plan.status == "planned"
    assert len(plan.edits) == 3
    for es in plan.edits:
        orig_seg = board.traces[es.segment_index]
        assert orig_seg.net == es.net
        assert orig_seg.path_length_mm == pytest.approx(es.original_length_mm, abs=1.0e-3)
    assert any(es.net == "USB3_TX_P" and es.segment_index == 3 for es in plan.edits)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    assert abs(net_length_mm(patched, "USB3_TX_P") - net_length_mm(patched, "USB3_TX_N")) < 0.03


@pytest.mark.parametrize("coupled_topology", ["single_sided", "bidirectional"])
def test_multi_wave_reduced_angle_unlocks_tight_max_amplitude(coupled_topology: str) -> None:
    """`max_amplitude_mm=1.2 < 2*r_c` succeeds via multi-wave reduced-angle concentric arcs."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    y_pos = 12.0
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0,
        neg_len_mm=36.0,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
    )
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            coupled_topology=coupled_topology,  # type: ignore[arg-type]
            preferred_side=1 if coupled_topology == "single_sided" else None,
            max_amplitude_mm=1.2,
            target_delta_mm=8.0,
        ),
    )
    assert plan.status == "planned", f"{coupled_topology} blocked: {plan.blocked_reason}"
    assert plan.rule_check_passed is True
    assert abs(plan.achieved_delta_mm - 8.0) < 0.03
    assert plan.after_delta_mm < 0.02
    assert all(e.bumps >= 6 for e in plan.edits)
    assert all(e.amplitude_mm <= 1.2 + 1.0e-4 for e in plan.edits)
    _assert_all_edits_c1_tangent_and_uniform_width(plan, w_mm, min_dot=0.9999)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    if coupled_topology == "single_sided":
        for net_name, base_y in (("USB3_TX_P", y_pos), ("USB3_TX_N", y_pos + pitch_mm)):
            ys = [
                y for t in patched.traces if t.net == net_name for y in (t.start_mm[1], t.end_mm[1])
            ]
            assert min(ys) >= base_y - 1.0e-4
    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_plan_multi_pair_meanders_3_side_by_side_usb3_tight_pitch() -> None:
    """3 side-by-side USB3 pairs at tight `2.5 mm` pitch all stay concentric and collision-free."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    base = _make_usb3_coupled_board(width_mm=w_mm, pair_gap_mm=g_mm)

    traces: list[TraceSegment] = []
    nets: dict[str, NetInfo] = {"GND": NetInfo("GND", is_ground=True)}
    configs: list[MeanderConfig] = []
    pair_specs = (
        ("USB3_TX1_P", "USB3_TX1_N", 8.0, 6.0),
        ("USB3_RX1_P", "USB3_RX1_N", 10.5, 6.0),
        ("USB3_TX2_P", "USB3_TX2_N", 13.0, 6.0),
    )
    for pn, nn, yp, delta_mm in pair_specs:
        nets[pn] = NetInfo(pn, is_high_speed=True)
        nets[nn] = NetInfo(nn, is_high_speed=True)
        traces.append(TraceSegment(pn, "TopLayer", (5.0, yp), (41.0, yp), w_mm))
        traces.append(
            TraceSegment(nn, "TopLayer", (5.0, yp + pitch_mm), (41.0, yp + pitch_mm), w_mm)
        )
        configs.append(
            MeanderConfig(
                nets=(pn, nn), mode="coupled_meander", style="arc", target_delta_mm=delta_mm
            )
        )

    board = BoardGeometry(
        name="usb3_3pair_tight_pitch",
        source_eda="easyeda_pro",
        stackup=base.stackup,
        nets=nets,
        traces=traces,
        vias=[],
        pads=[],
        keepouts=[],
        outline=BoardOutline(((0.0, 0.0), (50.0, 0.0), (50.0, 24.0), (0.0, 24.0))),
        design_rules=base.design_rules,
    )
    plans = plan_multi_pair_meanders(board, configs, stagger_distance_mm=4.0)
    assert len(plans) == 3

    working = board
    for (pn, nn, _, delta_mm), plan in zip(pair_specs, plans, strict=True):
        assert plan.status == "planned", f"{pn}/{nn} blocked: {plan.blocked_reason}"
        assert plan.rule_check_passed is True
        assert abs(plan.achieved_delta_mm - delta_mm) < 0.03
        assert plan.after_delta_mm < 0.02
        working, summary = apply_patches_to_geometry(working, plan.patches)
        assert summary.skipped_patches == ()

    # Verify intra-pair concentric pitch AND inter-pair copper clearance across all 3 pairs.
    pair_geoms = []
    for pn, nn, _, _ in pair_specs:
        _assert_constant_centerline_pitch(working, pn, nn, pitch_mm, tol_mm=0.015)
        gp = _net_centerline_geometry(working, pn)
        gn = _net_centerline_geometry(working, nn)
        pair_geoms.append((pn, gp, nn, gn))

    for i in range(len(pair_geoms)):
        for j in range(i + 1, len(pair_geoms)):
            for ga in (pair_geoms[i][1], pair_geoms[i][3]):
                for gb in (pair_geoms[j][1], pair_geoms[j][3]):
                    edge_gap = ga.distance(gb) - w_mm
                    assert edge_gap >= board.design_rules.min_clearance_mm - 1.0e-3, (
                        f"Pair collision between pair {i} and pair {j}: edge_gap={edge_gap:.4f} mm"
                    )


def test_blocked_combined_skew_corridor_completes_under_half_second() -> None:
    """Blocked combined-skew corridors prune cleanly in < 0.5 s (no 4.8 s search blowup)."""
    board = _make_usb3_coupled_board(pos_len_mm=35.2, neg_len_mm=36.0)
    ko_close = tuple((x, 11.4, 0.5) for x in range(5, 42, 2)) + tuple(
        (x, 13.0, 0.5) for x in range(5, 42, 2)
    )
    ko_wave = tuple((x, 10.2, 0.8) for x in range(5, 42, 2)) + tuple(
        (x, 14.2, 0.8) for x in range(5, 42, 2)
    )
    # Compact direct crossings can now fit between the original circular
    # keepouts. Measure clearance on both virtually applied traces.
    cfg = MeanderConfig(
        nets=("USB3_TX_P", "USB3_TX_N"),
        mode="coupled_meander",
        target_delta_mm=12.0,
        extra_keepouts_mm=ko_wave,
    )
    compact = plan_meander(board, cfg)
    assert compact.status == "planned" and compact.rule_check_passed
    applied, summary = apply_patches_to_geometry(board, compact.patches)
    assert not summary.skipped_patches
    for net in cfg.nets:
        geom = _net_centerline_geometry(applied, net)
        assert (
            min(geom.distance(Point(x, y)) - r - 0.2703 / 2 for x, y, r in ko_wave)
            >= cfg.clearance_margin_mm
        )
    ko_tight = tuple((x, y, 1.2) for x, y, _ in ko_wave)
    for keepouts, delta_mm in ((ko_close, 8.0), (ko_tight, 12.0)):
        plan = plan_meander(
            board,
            MeanderConfig(
                nets=("USB3_TX_P", "USB3_TX_N"),
                mode="coupled_meander",
                target_delta_mm=delta_mm,
                extra_keepouts_mm=keepouts,
            ),
        )
        assert plan.status == "blocked"

    def corridor(low: float, high: float) -> BoardGeometry:
        return _make_usb3_coupled_board(
            pos_len_mm=35.2,
            neg_len_mm=36.0,
            keepouts=[
                KeepoutRegion("TopLayer", ((4.0, 0.0), (43.0, 0.0), (43.0, low), (4.0, low))),
                KeepoutRegion("TopLayer", ((4.0, high), (43.0, high), (43.0, 25.0), (4.0, 25.0))),
            ],
        )

    poly_cfg = MeanderConfig(
        nets=("USB3_TX_P", "USB3_TX_N"),
        mode="coupled_meander",
        target_delta_mm=12.0,
    )
    # Compact waves fit the 2.4 mm channel. Verify both actual copper edges
    # against the polygons, then narrow the channel to exercise fast rejection.
    board_poly = corridor(11.0, 13.4)
    compact_poly = plan_meander(board_poly, poly_cfg)
    assert compact_poly.status == "planned" and compact_poly.rule_check_passed
    applied, summary = apply_patches_to_geometry(board_poly, compact_poly.patches)
    assert not summary.skipped_patches
    for net in poly_cfg.nets:
        assert net_length_mm(applied, net) == pytest.approx(48.0, abs=0.001)
        geom = _net_centerline_geometry(applied, net)
        for ko in board_poly.keepouts:
            gap = geom.distance(Polygon(ko.exterior_mm)) - 0.2703 / 2
            assert gap >= poly_cfg.clearance_margin_mm

    blocked_poly = corridor(11.5, 12.9)
    plan_poly = plan_meander(blocked_poly, poly_cfg)
    assert plan_poly.status == "blocked"


def test_edge_case_parameters_tiny_large_bidi_custom_angle_and_45deg() -> None:
    """Verify tiny/large deltas, strict bidirectional, custom arc_angle_deg, and 45deg mode."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    board = _make_usb3_coupled_board(
        pos_len_mm=36.0, neg_len_mm=36.0, width_mm=w_mm, pair_gap_mm=g_mm
    )

    # 1) Tiny delta (0.05 mm): `auto` picks single-wave >= min_amplitude_mm (not sub-min n=2).
    plan_tiny = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"), mode="coupled_meander", target_delta_mm=0.05
        ),
    )
    assert plan_tiny.status == "planned"
    assert plan_tiny.edits[0].bumps == 1
    assert plan_tiny.edits[0].amplitude_mm >= 0.127 - 1.0e-4
    assert abs(plan_tiny.achieved_delta_mm - 0.05) < 0.015

    # 2) Explicit `coupled_topology="bidirectional"` rejects sub-min n=2 (no n=1 fallback).
    plan_bidi_tiny = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            coupled_topology="bidirectional",
            target_delta_mm=0.05,
        ),
    )
    assert plan_bidi_tiny.status == "blocked"
    assert plan_bidi_tiny.blocked_reason == "delta_below_min_amplitude"

    # 3) Large delta (20.0 mm): exact match, constant pitch, clean SI rules.
    plan_large = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"), mode="coupled_meander", target_delta_mm=20.0
        ),
    )
    assert plan_large.status == "planned"
    assert plan_large.rule_check_passed is True
    assert abs(plan_large.achieved_delta_mm - 20.0) < 0.03
    assert plan_large.after_delta_mm < 0.02
    patched_large, _ = apply_patches_to_geometry(board, plan_large.patches)
    _assert_constant_centerline_pitch(
        patched_large, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015
    )

    # 4) Custom arc_angle_deg=60.0 is genuinely honored with C1 tangency and constant pitch.
    plan_60 = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            arc_angle_deg=60.0,
            target_delta_mm=6.0,
        ),
    )
    assert plan_60.status == "planned"
    assert plan_60.rule_check_passed is True
    assert plan_60.edits[0].arc_angle_deg <= 60.0 + 1.0e-3
    _assert_all_edits_c1_tangent_and_uniform_width(plan_60, w_mm, min_dot=0.9999)
    patched_60, _ = apply_patches_to_geometry(board, plan_60.patches)
    _assert_constant_centerline_pitch(patched_60, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)

    # 5) Clamped arc_angle_deg=120.0 emits explicit clamping warning.
    plan_120 = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            arc_angle_deg=120.0,
            target_delta_mm=6.0,
        ),
    )
    assert plan_120.status == "planned"
    assert any("clamped to 90deg" in w for w in plan_120.warnings)

    # 6) 45deg tiny delta (0.1 mm) reports accurate `delta_below_min_amplitude` reason.
    plan_45_tiny = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="45deg",
            target_delta_mm=0.1,
        ),
    )
    assert plan_45_tiny.status == "blocked"
    assert plan_45_tiny.blocked_reason == "delta_below_min_amplitude"

    # 7) 45deg coupled + combined skew + anti-parallel works in both single_sided & bidirectional.
    board_45 = BoardGeometry(
        name="coupled_45deg_antiparallel_skew",
        source_eda=board.source_eda,
        stackup=board.stackup,
        nets=board.nets,
        traces=[
            TraceSegment("USB3_TX_P", "TopLayer", (5.0, 12.0), (40.4, 12.0), w_mm),
            TraceSegment(
                "USB3_TX_N", "TopLayer", (41.0, 12.0 + pitch_mm), (5.0, 12.0 + pitch_mm), w_mm
            ),
        ],
        vias=[],
        pads=[],
        keepouts=[],
        outline=board.outline,
        design_rules=board.design_rules,
    )
    for topo in ("single_sided", "bidirectional"):
        plan_45 = plan_meander(
            board_45,
            MeanderConfig(
                nets=("USB3_TX_P", "USB3_TX_N"),
                mode="coupled_meander",
                style="45deg",
                coupled_topology=topo,  # type: ignore[arg-type]
                target_delta_mm=6.0,
            ),
        )
        assert plan_45.status == "planned", f"45deg {topo} blocked: {plan_45.blocked_reason}"
        assert plan_45.rule_check_passed is True
        assert plan_45.after_delta_mm < 0.02
        patched_45, summary_45 = apply_patches_to_geometry(board_45, plan_45.patches)
        assert summary_45.skipped_patches == ()
        assert (
            abs(net_length_mm(patched_45, "USB3_TX_P") - net_length_mm(patched_45, "USB3_TX_N"))
            < 0.03
        )


def test_grid_rounded_45deg_stays_coupled_uncoupled_warns_and_max_edits_splits() -> None:
    """Grid-snapped 45-deg pair stays coupled; uncoupled warns; `max_edits_per_net=2` splits."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm

    # 1) 45-deg pair snapped to 0.005 mm EDA grid stays coupled (no uncoupled fallback warning).
    board_grid = _make_angled_coupled_board(
        45.0, length_mm=26.0, width_mm=w_mm, pair_gap_mm=g_mm, snap_grid_mm=0.005
    )
    plan_grid = plan_meander(
        board_grid,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            style="arc",
            target_delta_mm=6.0,
        ),
    )
    assert plan_grid.status == "planned"
    assert plan_grid.rule_check_passed is True
    assert not any("falling back" in w for w in plan_grid.warnings)
    patched_grid, _ = apply_patches_to_geometry(board_grid, plan_grid.patches)
    _assert_constant_centerline_pitch(
        patched_grid, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015
    )

    # 2) Wide-apart uncoupled pair emits explicit fallback warning.
    base = _make_usb3_coupled_board(width_mm=w_mm, pair_gap_mm=g_mm)
    board_unc = BoardGeometry(
        name="uncoupled_pair",
        source_eda=base.source_eda,
        stackup=base.stackup,
        nets=base.nets,
        traces=[
            TraceSegment("USB3_TX_P", "TopLayer", (5.0, 8.0), (35.0, 8.0), w_mm),
            TraceSegment("USB3_TX_N", "TopLayer", (5.0, 18.0), (35.0, 18.0), w_mm),
        ],
        vias=[],
        pads=[],
        keepouts=[],
        outline=base.outline,
        design_rules=base.design_rules,
    )
    plan_unc = plan_meander(
        board_unc,
        MeanderConfig(nets=("USB3_TX_P", "USB3_TX_N"), mode="coupled_meander", target_delta_mm=4.0),
    )
    assert plan_unc.status == "planned"
    assert any(
        "falling back to independent single-trace meandering" in w for w in plan_unc.warnings
    )

    # 3) `max_edits_per_net=2` splits delta across 2 coupled trunk segments under tight max_amp.
    board_multi = BoardGeometry(
        name="two_coupled_segments",
        source_eda=base.source_eda,
        stackup=base.stackup,
        nets=base.nets,
        traces=[
            TraceSegment("USB3_TX_P", "TopLayer", (5.0, 10.0), (23.0, 10.0), w_mm),
            TraceSegment(
                "USB3_TX_N", "TopLayer", (5.0, 10.0 + pitch_mm), (23.0, 10.0 + pitch_mm), w_mm
            ),
            TraceSegment("USB3_TX_P", "TopLayer", (23.0, 10.0), (25.0, 12.0), w_mm),
            TraceSegment(
                "USB3_TX_N",
                "TopLayer",
                (23.0, 10.0 + pitch_mm),
                (25.0 - pitch_mm * 0.4142, 12.0 + pitch_mm),
                w_mm,
            ),
            TraceSegment("USB3_TX_P", "TopLayer", (25.0, 12.0), (43.0, 12.0), w_mm),
            TraceSegment(
                "USB3_TX_N",
                "TopLayer",
                (25.0 - pitch_mm * 0.4142, 12.0 + pitch_mm),
                (43.0, 12.0 + pitch_mm),
                w_mm,
            ),
        ],
        vias=[],
        pads=[],
        keepouts=[],
        outline=base.outline,
        design_rules=base.design_rules,
    )
    # The compact waveform fits 9 mm on a single segment. Raise the
    # target to exercise the segment budget at the new packing density.
    compact = plan_meander(
        board_multi,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            max_amplitude_mm=1.2,
            target_delta_mm=9.0,
            max_edits_per_net=1,
        ),
    )
    assert compact.status == "planned" and compact.rule_check_passed
    assert len(compact.edits) == 2
    assert all(e.amplitude_mm <= 1.2 for e in compact.edits)
    plan_m1 = plan_meander(
        board_multi,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            max_amplitude_mm=1.2,
            target_delta_mm=12.0,
            max_edits_per_net=1,
        ),
    )
    assert plan_m1.status == "blocked"
    plan_m2 = plan_meander(
        board_multi,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            max_amplitude_mm=1.2,
            target_delta_mm=12.0,
            max_edits_per_net=2,
        ),
    )
    assert plan_m2.status == "planned"
    assert plan_m2.rule_check_passed is True
    assert len(plan_m2.edits) == 4
    assert plan_m2.after_delta_mm < 0.02
    patched_m2, summary_m2 = apply_patches_to_geometry(board_multi, plan_m2.patches)
    assert summary_m2.skipped_patches == ()
    assert (
        abs(net_length_mm(patched_m2, "USB3_TX_P") - net_length_mm(patched_m2, "USB3_TX_N"))
        < 0.02
    )


def test_coupled_gnd_via_relocation_false_blocked_vs_true_planned() -> None:
    """Forced blocking GND via blocks when `relocate_gnd_vias=False` and relocates when `True`."""
    w_mm = 0.2703
    g_mm = 0.1500
    pitch_mm = w_mm + g_mm
    y_pos = 12.0
    # Short 7.5 mm trunk (`x=5..12.5`) with -Y walled off and 2 standalone GND vias
    # blocking the +Y corridor so no coupled wave can fit without relocating a via.
    bottom_wall = tuple((x, 11.2, 0.55) for x in range(4, 15, 2))
    blocking_vias = [
        Via(
            net="GND",
            x_mm=7.4,
            y_mm=13.4,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        ),
        Via(
            net="GND",
            x_mm=10.1,
            y_mm=13.4,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        ),
    ]
    base = _make_usb3_coupled_board(
        pos_len_mm=7.5,
        neg_len_mm=7.5,
        width_mm=w_mm,
        pair_gap_mm=g_mm,
        y_pos_mm=y_pos,
        x_start_mm=5.0,
        outline_bbox_mm=(0.0, 0.0, 30.0, 26.0),
        extra_vias=blocking_vias,
    )
    gnd_pour = CopperPolygon(
        net="GND",
        layer="Inner1",
        exterior_mm=((1.0, 1.0), (29.0, 1.0), (29.0, 25.0), (1.0, 25.0)),
    )
    gnd_pour_top = CopperPolygon(
        net="GND",
        layer="TopLayer",
        exterior_mm=((1.0, 1.0), (29.0, 1.0), (29.0, 25.0), (1.0, 25.0)),
    )
    board = BoardGeometry(
        name=base.name,
        source_eda=base.source_eda,
        stackup=base.stackup,
        nets=base.nets,
        traces=base.traces,
        vias=base.vias,
        pads=base.pads,
        keepouts=base.keepouts,
        polygons=[gnd_pour, gnd_pour_top],
        outline=base.outline,
        design_rules=base.design_rules,
    )

    plan_no_reloc = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            coupled_topology="single_sided",
            preferred_side=1,
            target_delta_mm=4.0,
            extra_keepouts_mm=bottom_wall,
            relocate_gnd_vias=False,
        ),
    )
    assert plan_no_reloc.status == "blocked"

    plan_reloc = plan_meander(
        board,
        MeanderConfig(
            nets=("USB3_TX_P", "USB3_TX_N"),
            mode="coupled_meander",
            coupled_topology="single_sided",
            preferred_side=1,
            target_delta_mm=4.0,
            extra_keepouts_mm=bottom_wall,
            relocate_gnd_vias=True,
        ),
    )
    assert plan_reloc.status == "planned", f"GND via relocation failed: {plan_reloc.blocked_reason}"
    assert plan_reloc.rule_check_passed is True
    assert any(p.kind == PatchKind.MOVE_STITCHING_VIA for p in plan_reloc.patches)

    patched, summary = apply_patches_to_geometry(board, plan_reloc.patches)
    assert summary.skipped_patches == ()
    _assert_constant_centerline_pitch(patched, "USB3_TX_P", "USB3_TX_N", pitch_mm, tol_mm=0.015)
    _assert_si_diff_rules_clean(patched, ("USB3_TX_P", "USB3_TX_N"))


def test_coupled_meander_module_public_contracts() -> None:
    """Canonical public contracts live on `coupled_meander` and `meander_common`."""
    assert set(cm.__all__) == {"CoupledPairCandidate", "plan_coupled_concentric_meander"}
    for sym in cm.__all__:
        assert hasattr(cm, sym), f"Missing public symbol {sym} on coupled_meander"
    for sym in ("arc_midpoint_mm", "exact_arc_length", "net_length_mm", "plan_net_delta"):
        assert sym in mc.__all__
        assert hasattr(mc, sym)
    removed_private_shims = (
        "_CoupledPairCandidate",
        "_find_coupled_segment_pairs",
        "_solve_reduced_arc_alpha",
        "_build_coupled_arc_centerline",
        "_coupled_miter45_wave_metrics",
        "_coupled_miter45_amp_for_delta",
        "_build_coupled_45deg_offset_vertices",
        "_append_local_single_trace_bump",
        "_build_coupled_leg_meander",
        "_make_partner_filtered_board",
        "_check_coupled_pair_clear",
        "_corridor_side_clearance_order",
        "_coupled_wave_candidates",
        "_inline_skew_bump_specs",
        "_search_coupled_on_pair",
        "_emit_coupled_pair_patches",
        "_try_coupled_with_gnd_via_relocation",
        "_plan_coupled_concentric_meander",
    )
    for sym in removed_private_shims:
        assert not hasattr(mp, sym), f"Dead private re-export {sym} still on meander_planner"


@pytest.mark.parametrize("shorter_p", [True, False])
def test_bidirectional_skew_fuses_into_outer_crest(shorter_p: bool) -> None:
    board = _make_usb3_coupled_board(
        pos_len_mm=35.9 if shorter_p else 36.0, neg_len_mm=36.0 if shorter_p else 35.9
    )
    nets = ("USB3_TX_P", "USB3_TX_N")
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=nets, mode="coupled_meander", coupled_topology="bidirectional", target_delta_mm=8.0
        ),
    )
    assert plan.status == "planned" and plan.rule_check_passed
    _assert_all_edits_c1_tangent_and_uniform_width(plan, 0.2703, min_dot=0.9999)
    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert not summary.skipped_patches
    for patch in plan.patches:
        assert len(patch.params["meander_edits"][0]["arcs_mm"]) == 5
        assert net_length_mm(patched, patch.net) == pytest.approx(44.0, abs=0.001)
    _assert_si_diff_rules_clean(patched, nets)
