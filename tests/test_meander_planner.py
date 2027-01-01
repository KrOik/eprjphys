"""Tests for deterministic differential length-matching (arc & 45-deg) planner."""

from __future__ import annotations

import inspect
import json
import math
import types
from pathlib import Path

import pytest
from shapely.geometry import LineString, Point, Polygon

from eprjphys.adapters import load_kicad_board
from eprjphys.adapters.kicad_pcb import _arc_geometry
from eprjphys.cli.main import main as cli_main
from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.patching.gate import invalidated_models_for_patch
from eprjphys.patching.meander_common import (
    arc_midpoint_mm,
    exact_arc_length,
    net_length_mm,
)
from eprjphys.patching.meander_planner import (
    MeanderConfig,
    plan_esd_and_crystal_fixes,
    plan_meander,
    plan_multi_pair_meanders,
    plan_pad_teardrop_pour,
)
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers import layout_audit
from eprjphys.solvers.diff_geometry_rules import SI_MEANDER_GEOMETRY, evaluate_diff_geometry_rules
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.route_quality import evaluate as evaluate_route_quality
from eprjphys.solvers.stitch_coverage import pad_shape


def _make_diff_board(
    *,
    pos_len_mm: float = 20.0,
    neg_len_mm: float = 22.0,
    width_mm: float = 0.2,
    pair_gap_mm: float = 0.2,
    extra_traces: list[TraceSegment] | None = None,
    extra_vias: list[Via] | None = None,
    extra_pads: list[Pad] | None = None,
    h_diel_mm: float = 0.12,
) -> BoardGeometry:
    """Create a clean 4-layer FR4 board with a straight USB differential pair."""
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
    traces = [
        TraceSegment("USB_DP", "TopLayer", (5.0, 10.0), (5.0 + pos_len_mm, 10.0), width_mm),
        TraceSegment(
            "USB_DM", "TopLayer", (5.0, 10.0 + pitch), (5.0 + neg_len_mm, 10.0 + pitch), width_mm
        ),
    ]
    if extra_traces:
        traces.extend(extra_traces)
    return BoardGeometry(
        name="meander_test_board",
        stackup=stackup,
        nets={
            "USB_DP": NetInfo("USB_DP", is_high_speed=True),
            "USB_DM": NetInfo("USB_DM", is_high_speed=True),
            "GND": NetInfo("GND", is_ground=True),
            "OTHER": NetInfo("OTHER"),
        },
        traces=traces,
        vias=list(extra_vias or ()),
        pads=list(extra_pads or ()),
        outline=BoardOutline(((0.0, 0.0), (40.0, 0.0), (40.0, 25.0), (0.0, 25.0))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15,
            hole_clearance_mm=0.2,
            min_trace_width_mm=0.12,
        ),
    )


def _arc_endpoint_tangents(
    sx: float, sy: float, ex: float, ey: float, angle_deg: float
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return exact unit tangents ``(t_start, t_end)`` of a Y-up CCW-positive arc."""
    dx = ex - sx
    dy = ey - sy
    chord = math.hypot(dx, dy)
    theta = math.radians(angle_deg)
    tan_half = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half) > 1.0e12 else (chord * 0.5) / tan_half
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
    return t_start, t_end


def _ordered_chain_tangents(
    edit: dict,
) -> list[
    tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
]:
    """Assemble lines_mm and arcs_mm into an ordered start->end chain with endpoint tangents."""
    items: list[
        tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]
    ] = []
    for ln in edit["lines_mm"]:
        sx, sy, ex, ey, _ = ln
        length = math.hypot(ex - sx, ey - sy)
        t = ((ex - sx) / length, (ey - sy) / length)
        items.append(((sx, sy), (ex, ey), t, t))
    for arc in edit["arcs_mm"]:
        sx, sy, ex, ey, ang, _ = arc
        t0, t1 = _arc_endpoint_tangents(sx, sy, ex, ey, ang)
        items.append(((sx, sy), (ex, ey), t0, t1))

    osx, osy, _, _, _ = edit["original_mm"]
    ordered = []
    remaining = list(items)
    cur = (osx, osy)
    while remaining:
        best_i = min(range(len(remaining)), key=lambda i: math.dist(remaining[i][0], cur))
        assert math.dist(remaining[best_i][0], cur) < 1e-6, (
            "Discontinuity in meander primitive chain"
        )
        nxt = remaining.pop(best_i)
        ordered.append(nxt)
        cur = nxt[1]
    return ordered


def _net_total_length(board: BoardGeometry, net: str) -> float:
    return sum(
        math.hypot(t.end_mm[0] - t.start_mm[0], t.end_mm[1] - t.start_mm[1])
        for t in board.traces
        if t.net == net
    )


def test_arc_meander_default_uniform_width_accuracy_and_c1_tangency() -> None:
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2)
    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )

    assert plan.status == "planned"
    assert plan.style == "arc"
    assert plan.nominal_width_mm == pytest.approx(0.2, abs=1e-6)
    assert abs(plan.achieved_delta_mm - 2.0) < 0.02
    assert plan.after_delta_mm < 0.02
    assert len(plan.patches) == 1

    patch = plan.patches[0]
    assert patch.kind == PatchKind.MEANDER_TRACE
    assert patch.net == "USB_DP"
    assert "si_impedance" in invalidated_models_for_patch(patch)

    # Lossless to_compact_dict check
    compact = patch.to_compact_dict()
    assert compact["kind"] == "meander_trace"
    assert compact["params"]["meander_edits"] == patch.params["meander_edits"]

    edit = patch.params["meander_edits"][0]
    assert edit["style"] == "arc"
    assert len(edit["arcs_mm"]) >= 4

    # Strict uniform width invariant across EVERY line and arc!
    for ln in edit["lines_mm"]:
        assert ln[4] == pytest.approx(0.2, abs=1e-9)
    for arc in edit["arcs_mm"]:
        assert arc[5] == pytest.approx(0.2, abs=1e-9)
        assert abs(arc[4]) == pytest.approx(90.0, abs=1e-6)

    # Exact path length & C1 tangency at every junction!
    chain = _ordered_chain_tangents(edit)
    _, _, oex, oey, _ = edit["original_mm"]
    assert math.dist(chain[-1][1], (oex, oey)) < 1e-6
    for (_, _, _, t_out), (_, _, t_in, _) in zip(chain, chain[1:], strict=False):
        dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
        assert dot == pytest.approx(1.0, abs=1e-6), f"C1 tangency violated: dot={dot}"

    # Verify exact analytical length of lines + arcs
    total_len = sum(math.hypot(ln[2] - ln[0], ln[3] - ln[1]) for ln in edit["lines_mm"]) + sum(
        exact_arc_length(a[0], a[1], a[2], a[3], a[4]) for a in edit["arcs_mm"]
    )
    assert abs((total_len - 20.0) - 2.0) < 0.02


def test_miter45_meander_accuracy_and_uniform_width() -> None:
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=21.8, width_mm=0.18)
    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), style="45deg", target_skew_ps=0.0),
    )

    assert plan.status == "planned"
    assert plan.style == "45deg"
    assert abs(plan.achieved_delta_mm - 1.8) < 0.02

    edit = plan.patches[0].params["meander_edits"][0]
    assert edit["style"] == "45deg"
    assert edit["arcs_mm"] == []
    assert len(edit["lines_mm"]) >= 5
    for ln in edit["lines_mm"]:
        assert ln[4] == pytest.approx(0.18, abs=1e-9)

    # Check consecutive segment angles are strictly 45 deg (never 90 deg or acute)!
    chain = _ordered_chain_tangents(edit)
    for (_, _, _, t_out), (_, _, t_in, _) in zip(chain, chain[1:], strict=False):
        dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
        assert dot >= math.cos(math.radians(45.5))


def test_uniform_width_never_widens_even_with_necked_pad_breakout() -> None:
    # Add a short 0.12mm pad-breakout neck next to a 20mm 0.22mm nominal trunk.
    neck = TraceSegment("USB_DP", "TopLayer", (4.0, 10.0), (5.0, 10.0), 0.12)
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.5, width_mm=0.22, extra_traces=[neck])
    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan.status == "planned"
    assert plan.nominal_width_mm == pytest.approx(0.22, abs=1e-6)
    for patch in plan.patches:
        for edit in patch.params["meander_edits"]:
            assert edit["original_mm"][4] == pytest.approx(0.22, abs=1e-6)
            for ln in edit["lines_mm"]:
                assert ln[4] == pytest.approx(0.22, abs=1e-9)
            for arc in edit["arcs_mm"]:
                assert arc[5] == pytest.approx(0.22, abs=1e-9)


def test_virtual_apply_convergence_and_non_editable_segments() -> None:
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2)
    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), arc_segments=12, target_skew_ps=0.0),
    )
    assert plan.status == "planned"

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.applied_patch_ids == (plan.patches[0].patch_id,)
    assert summary.skipped_patches == ()
    assert "si_impedance" in summary.invalidated_models

    # All newly created meander segments on USB_DP must be editable=False and width=0.2mm.
    dp_traces = [t for t in patched.traces if t.net == "USB_DP"]
    assert len(dp_traces) > 1
    assert all(not t.editable for t in dp_traces)
    assert all(abs(t.width_mm - 0.2) < 1e-9 for t in dp_traces)

    # Discretized chord length converges closely to the 22.0mm partner length!
    len_dp = _net_total_length(patched, "USB_DP")
    len_dm = _net_total_length(patched, "USB_DM")
    assert abs(len_dp - len_dm) < 0.03


def test_partner_and_obstacle_avoidance_plus_extra_keepouts() -> None:
    # USB_DM sits at y = 10.4 (above USB_DP at y = 10.0), so away-from-partner is side = -1.
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=21.5, width_mm=0.2)
    plan_clean = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan_clean.status == "planned"
    assert plan_clean.edits[0].side == -1  # Bumped away from USB_DM!

    # Now place a foreign via obstacle directly in the center of the y < 10.0 corridor.
    blocker_via = Via(
        "OTHER",
        15.0,
        9.2,
        drill_mm=0.3,
        pad_mm=0.8,
        start_layer="TopLayer",
        end_layer="BottomLayer",
    )
    board_obs = _make_diff_board(
        pos_len_mm=20.0, neg_len_mm=21.5, width_mm=0.2, extra_vias=[blocker_via]
    )
    plan_obs = plan_meander(
        board_obs,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan_obs.status == "planned"
    patched_obs, _ = apply_patches_to_geometry(board_obs, plan_obs.patches)
    for tr in patched_obs.traces:
        if tr.net == "USB_DP":
            dist = LineString((tr.start_mm, tr.end_mm)).distance(Point(15.0, 9.2))
            assert dist >= 0.4 + 0.1 + 0.15 - 1e-6

    # Also test extra_keepouts_mm (simulating a DRC rollback retry coordinate).
    plan_retry = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            target_skew_ps=0.0,
            extra_keepouts_mm=((15.0, 9.3, 0.8),),
        ),
    )
    assert plan_retry.status == "planned"
    patched_retry, _ = apply_patches_to_geometry(board, plan_retry.patches)
    excursion_segs = [
        tr
        for tr in patched_retry.traces
        if tr.net == "USB_DP"
        and (abs(tr.start_mm[1] - 10.0) > 1e-5 or abs(tr.end_mm[1] - 10.0) > 1e-5)
    ]
    assert excursion_segs
    for tr in excursion_segs:
        dist = LineString((tr.start_mm, tr.end_mm)).distance(Point(15.0, 9.3))
        assert dist >= 0.8 + 0.1 - 1e-6


@pytest.mark.parametrize("angle_deg", [45.0, 60.0, 90.0, 180.0])
def test_configurable_arc_angle_spacing_and_amplitude(angle_deg: float) -> None:
    board = _make_diff_board(pos_len_mm=24.0, neg_len_mm=26.0, width_mm=0.2)
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            style="arc",
            arc_angle_deg=angle_deg,
            spacing_mm=0.5,
            min_amplitude_mm=0.35,
            max_amplitude_mm=2.5,
            target_skew_ps=0.0,
        ),
    )
    assert plan.status == "planned"
    assert abs(plan.achieved_delta_mm - 2.0) < 0.02
    assert plan.edits[0].spacing_mm == pytest.approx(0.5, abs=1e-6)
    assert plan.edits[0].amplitude_mm >= 0.35 - 1e-6
    assert plan.edits[0].amplitude_mm <= 2.5 + 1e-6

    edit = plan.patches[0].params["meander_edits"][0]
    chain = _ordered_chain_tangents(edit)
    for (_, _, _, t_out), (_, _, t_in, _) in zip(chain, chain[1:], strict=False):
        dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
        assert dot == pytest.approx(1.0, abs=1e-5)

    if angle_deg == 180.0:
        assert any(abs(abs(a[4]) - 180.0) < 1e-6 for a in edit["arcs_mm"])
    else:
        assert all(abs(abs(a[4]) - angle_deg) < 1e-6 for a in edit["arcs_mm"])


def test_coupled_meander_and_single_net_modes() -> None:
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=20.5, width_mm=0.2)
    # Coupled meander: add +1.5mm to the pair while equalizing intra-pair skew.
    coupled = plan_meander(
        board,
        MeanderConfig(
            pair="USB_D",
            mode="coupled_meander",
            target_delta_mm=1.5,
        ),
    )
    assert coupled.status == "planned"
    assert len(coupled.patches) == 2
    assert coupled.after_delta_mm < 0.02

    patched, summary = apply_patches_to_geometry(board, coupled.patches)
    assert len(summary.applied_patch_ids) == 2
    len_dp = _net_total_length(patched, "USB_DP")
    len_dm = _net_total_length(patched, "USB_DM")
    assert abs(len_dp - 22.0) < 0.05
    assert abs(len_dm - 22.0) < 0.05

    # Single net mode
    single = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP",),
            mode="single_net",
            target_delta_mm=1.2,
        ),
    )
    assert single.status == "planned"
    assert abs(single.achieved_delta_mm - 1.2) < 0.02


def test_already_matched_within_interface_profile_skew() -> None:
    # USB 2.0 HS profile max_skew_ps is 80ps (~12mm); 0.5mm mismatch is already matched!
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=20.5, width_mm=0.2)
    plan = plan_meander(board, MeanderConfig(nets=("USB_DP", "USB_DM")))
    assert plan.status == "already_matched"
    assert plan.patches == ()
    assert plan.target_skew_ps is not None


def test_si_keepout_zone_integration(monkeypatch: pytest.MonkeyPatch) -> None:
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=21.5, width_mm=0.2)

    fake_mod = types.ModuleType("eprjphys.solvers.diff_geometry_rules")

    def _fake_extract(b: BoardGeometry) -> list[dict]:
        # 1.5mm crystal keepout blocking the center of the y < 10.0 side
        return [
            {
                "x_mm": 15.0,
                "y_mm": 8.8,
                "radius_mm": 1.5,
                "layer": "TopLayer",
                "reason": "SI_XTAL_PROXIMITY",
            }
        ]

    fake_mod.extract_si_keepout_zones = _fake_extract  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "eprjphys.patching.meander_planner._load_diff_geometry_rules",
        lambda: fake_mod,
    )

    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan.status == "planned"
    patched, _ = apply_patches_to_geometry(board, plan.patches)
    xtal_pt = Point(15.0, 8.8)
    excursion_segs = [
        tr
        for tr in patched.traces
        if tr.net == "USB_DP"
        and (abs(tr.start_mm[1] - 10.0) > 1e-5 or abs(tr.end_mm[1] - 10.0) > 1e-5)
    ]
    assert excursion_segs
    for tr in excursion_segs:
        # Every meander excursion segment must stay completely outside the 1.5mm crystal keepout!
        seg_line = LineString((tr.start_mm, tr.end_mm))
        assert seg_line.distance(xtal_pt) >= 1.5 + 0.1 - 1e-2

    # Real diff_geometry_rules integration: actual crystal component Y1 creates a 1.5mm keepout!
    monkeypatch.undo()
    from eprjphys.core.ir import Component

    xtal_comp = Component(
        refdes="Y1",
        component_id="comp_y1",
        layer="TopLayer",
        x_mm=15.0,
        y_mm=7.8,
        value="8MHz",
        footprint="SMD-3225",
    )
    xtal_pad = Pad("Y1", "1", "XTAL_IN", "TopLayer", 15.0, 7.8, 1.0, 1.0)
    board_xtal = _make_diff_board(
        pos_len_mm=20.0, neg_len_mm=21.5, width_mm=0.2, extra_pads=[xtal_pad]
    )
    board_xtal.components.append(xtal_comp)

    plan_real = plan_meander(
        board_xtal,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan_real.status == "planned"
    assert plan_real.rule_check_passed is True
    patched_real, _ = apply_patches_to_geometry(board_xtal, plan_real.patches)
    real_excursions = [
        tr
        for tr in patched_real.traces
        if tr.net == "USB_DP"
        and (abs(tr.start_mm[1] - 10.0) > 1e-5 or abs(tr.end_mm[1] - 10.0) > 1e-5)
    ]
    assert real_excursions
    for tr in real_excursions:
        assert LineString((tr.start_mm, tr.end_mm)).distance(Point(15.0, 7.8)) >= 1.5 - 0.05


def test_calibrated_meander_defaults_preferred_amplitude_and_acceptable_tolerance() -> None:
    cfg = MeanderConfig()
    assert cfg.min_amplitude_mm == pytest.approx(0.127, abs=1e-6)  # 5 mil
    assert cfg.spacing_ratio == pytest.approx(3.5, abs=1e-6)
    assert cfg.acceptable_tolerance_mm == pytest.approx(0.254, abs=1e-6)  # 10 mil
    assert cfg.max_edits_per_net == 1
    assert cfg.relocate_gnd_vias is True
    assert cfg.allow_via_between_pads is True

    # Preferred amplitude selects bump count closest to preferred_amplitude_mm with 0.00mm residual.
    board = _make_diff_board(pos_len_mm=24.0, neg_len_mm=27.0, width_mm=0.25)
    plan_tall = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            preferred_amplitude_mm=1.8,
            target_skew_ps=0.0,
        ),
    )
    plan_low = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            preferred_amplitude_mm=0.6,
            target_skew_ps=0.0,
        ),
    )
    assert plan_tall.status == "planned"
    assert plan_low.status == "planned"
    assert plan_tall.after_delta_mm < 0.02
    assert plan_low.after_delta_mm < 0.02
    assert plan_low.edits[0].bumps > plan_tall.edits[0].bumps
    assert plan_low.edits[0].amplitude_mm < plan_tall.edits[0].amplitude_mm

    # Residual within acceptable_tolerance_mm (10 mil = 0.254 mm) is accepted cleanly on 1 segment
    # without emitting a partial-match warning or splitting across multiple choppy segments.
    board_tight = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2)
    # Constrain USB_DP with max_amplitude_mm on a short segment so max delta is ~1.82 mm
    # (residual ~0.18 mm <= 0.254 mm).
    board_tight.traces = [
        TraceSegment("USB_DP", "TopLayer", (5.0, 10.0), (9.2, 10.0), 0.2),
        TraceSegment("USB_DP", "TopLayer", (9.2, 10.0), (25.0, 10.0), 0.2),
        TraceSegment("USB_DM", "TopLayer", (5.0, 10.4), (27.0, 10.4), 0.2),
    ]
    # Block second segment on both sides with foreign vias so only the 4.2mm segment can meander.
    board_tight.vias.extend(
        [
            Via("OTHER", x, y, 0.3, 0.7, "TopLayer", "BottomLayer")
            for x in (11.0, 14.0, 17.0, 20.0, 23.0)
            for y in (9.55, 10.85)
        ]
    )
    plan_accept = plan_meander(
        board_tight,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            max_amplitude_mm=1.08,
            max_edits_per_net=2,
            target_skew_ps=0.0,
        ),
    )
    assert plan_accept.status == "planned"
    assert len(plan_accept.edits) == 1
    assert plan_accept.after_delta_mm <= 0.254 + 1e-6
    assert not any("Partial" in w for w in plan_accept.warnings)


def test_single_segment_concentration_max_edits_per_net_default_one() -> None:
    """By default (`max_edits_per_net=1`), NEVER split a net's meander across 2 segments."""
    stackup = _make_diff_board().stackup
    # USB_DP has two segments: a longer 11mm segment tightly boxed by obstacles (max ~0.8mm delta)
    # and a 10mm open segment that can cleanly absorb the full +2.2mm delta in a single meander!
    traces = [
        TraceSegment("USB_DP", "TopLayer", (4.0, 10.0), (15.0, 10.0), 0.2),
        TraceSegment("USB_DP", "TopLayer", (15.0, 10.0), (25.0, 10.0), 0.2),
        TraceSegment("USB_DM", "TopLayer", (4.0, 10.4), (27.2, 10.4), 0.2),
        # Foreign trace hugging first segment (x=4..15) at y=9.60 limiting H_avail there.
        TraceSegment("OTHER", "TopLayer", (4.0, 9.60), (15.0, 9.60), 0.2),
    ]
    board = BoardGeometry(
        name="single_seg_concentration",
        stackup=stackup,
        nets={
            "USB_DP": NetInfo("USB_DP", is_high_speed=True),
            "USB_DM": NetInfo("USB_DM", is_high_speed=True),
            "OTHER": NetInfo("OTHER"),
        },
        traces=traces,
        outline=BoardOutline(((0.0, 0.0), (35.0, 0.0), (35.0, 20.0), (0.0, 20.0))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15, hole_clearance_mm=0.2, min_trace_width_mm=0.12
        ),
    )

    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan.status == "planned"
    # Strictly 1 segment edited — skipped partial first segment and put full +2.2mm on index 1!
    assert len(plan.edits) == 1
    assert plan.edits[0].segment_index == 1
    assert len(plan.patches) == 1
    assert len(plan.patches[0].params["meander_edits"]) == 1
    assert abs(plan.achieved_delta_mm - 2.2) < 0.02
    assert plan.after_delta_mm < 0.02

    # Even if BOTH segments are height-limited so neither can hit +5.0mm alone,
    # max_edits_per_net=1 still emits ONLY 1 edit, while max_edits_per_net=2 uses both.
    board_both_capped = _make_diff_board(pos_len_mm=20.0, neg_len_mm=25.0, width_mm=0.2)
    board_both_capped.traces = [
        TraceSegment("USB_DP", "TopLayer", (4.0, 10.0), (14.0, 10.0), 0.2),
        TraceSegment("USB_DP", "TopLayer", (14.0, 10.0), (24.0, 10.0), 0.2),
        TraceSegment("USB_DM", "TopLayer", (4.0, 10.4), (29.0, 10.4), 0.2),
        TraceSegment("OTHER", "TopLayer", (4.0, 9.05), (24.0, 9.05), 0.2),
    ]
    plan_one = plan_meander(
        board_both_capped,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            max_amplitude_mm=0.55,
            max_edits_per_net=1,
            target_skew_ps=0.0,
        ),
    )
    assert plan_one.status == "planned"
    assert len(plan_one.edits) == 1

    plan_two = plan_meander(
        board_both_capped,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            max_amplitude_mm=0.55,
            max_edits_per_net=2,
            target_skew_ps=0.0,
        ),
    )
    assert plan_two.status == "planned"
    assert len(plan_two.edits) == 2
    assert plan_two.achieved_delta_mm > plan_one.achieved_delta_mm


def test_relocate_gnd_vias_moves_blocking_standalone_via_and_preserves_pad_vias() -> None:
    """Standalone GND stitching vias move out of the meander corridor before MEANDER_TRACE."""
    gnd_pour_poly = ((0.0, 0.0), (35.0, 0.0), (35.0, 25.0), (0.0, 25.0))
    # Place 3 standalone GND stitching vias right along y < 10.0 of a 4.6mm USB_DP segment
    # (leaving 0mm H_avail) so meandering is impossible unless those standalone GND vias are moved.
    blocking_gnd_1 = Via(
        "GND", 5.8, 9.38, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    blocking_gnd_2 = Via(
        "GND", 7.3, 9.38, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    blocking_gnd_3 = Via(
        "GND", 8.8, 9.38, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    # Also place a pad-adjacent GND decoupling via (< 0.85mm from C1 GND pad) — must NOT be moved!
    c1_pad = Pad("C1", "2", "GND", "TopLayer", 20.0, 8.0, 0.6, 0.6)
    pad_gnd_via = Via(
        "GND", 20.5, 8.0, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )

    board = _make_diff_board(
        pos_len_mm=4.6,
        neg_len_mm=6.6,
        width_mm=0.2,
        extra_vias=[blocking_gnd_1, blocking_gnd_2, blocking_gnd_3, pad_gnd_via],
        extra_pads=[c1_pad],
    )
    board.polygons.extend(
        [
            CopperPolygon("GND", "TopLayer", gnd_pour_poly),
            CopperPolygon("GND", "Inner1", gnd_pour_poly),
            CopperPolygon("GND", "BottomLayer", gnd_pour_poly),
        ]
    )

    # With relocate_gnd_vias=False, the meander is completely blocked on the 6mm segment.
    plan_fixed = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), relocate_gnd_vias=False, target_skew_ps=0.0),
    )
    assert plan_fixed.status == "blocked"

    # With default relocate_gnd_vias=True, standalone GND vias relocate cleanly onto GND pour!
    plan_flex = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan_flex.status == "planned"
    assert len(plan_flex.edits) == 1
    assert abs(plan_flex.achieved_delta_mm - 2.0) < 0.02

    via_patches = [p for p in plan_flex.patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
    meander_patches = [p for p in plan_flex.patches if p.kind == PatchKind.MEANDER_TRACE]
    assert 1 <= len(via_patches) <= 3
    assert len(meander_patches) == 1
    # MOVE_STITCHING_VIA must strictly precede MEANDER_TRACE!
    first_meander_idx = next(
        i for i, p in enumerate(plan_flex.patches) if p.kind == PatchKind.MEANDER_TRACE
    )
    assert all(plan_flex.patches.index(vp) < first_meander_idx for vp in via_patches)

    for vp in via_patches:
        compact_vp = vp.to_compact_dict()
        assert compact_vp["kind"] == "move_stitching_via"
        assert compact_vp["params"] == vp.params  # lossless!
        assert vp.params["action"] == "move"
        assert vp.params["to_mm"] is not None
        assert "return_path" in invalidated_models_for_patch(vp)
        # Never moved the C1 pad-adjacent GND via!
        assert math.dist(vp.params["from_mm"], (20.5, 8.0)) > 1.0

    patched, summary = apply_patches_to_geometry(board, plan_flex.patches)
    assert summary.skipped_patches == ()
    assert len(patched.vias) == len(board.vias)  # moved, not lost!
    # C1 pad-adjacent GND via untouched at (20.5, 8.0)
    assert any(math.dist((v.x_mm, v.y_mm), (20.5, 8.0)) < 1e-6 for v in patched.vias)
    # Every relocated GND via is inside the GND pour and >= 0.8 mm from all USB_DP meander segments!
    gnd_poly = Polygon(gnd_pour_poly)
    dp_lines = [LineString((t.start_mm, t.end_mm)) for t in patched.traces if t.net == "USB_DP"]
    for vp in via_patches:
        tx, ty = vp.params["to_mm"]
        assert gnd_poly.covers(Point(tx, ty).buffer(0.3))
        for dl in dp_lines:
            assert dl.distance(Point(tx, ty)) - 0.1 >= 0.80 - 1e-6


def test_move_stitching_via_delete_fallback_when_surrounded_within_4mm() -> None:
    """When a blocking standalone GND via has no legal move spot and has backup GND vias, delete."""
    # Short 3.6mm USB_DP segment (x=5.0..8.6) with a standalone GND via at (6.8, 9.38)
    # and two backup GND vias within 4mm, with GND pour restricted so no move spot exists.
    blocking_gnd = Via(
        "GND", 6.8, 9.38, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    backup_gnd_1 = Via(
        "GND", 4.5, 7.8, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    backup_gnd_2 = Via(
        "GND", 9.1, 7.8, drill_mm=0.3, pad_mm=0.6, start_layer="TopLayer", end_layer="BottomLayer"
    )
    board = _make_diff_board(
        pos_len_mm=3.6,
        neg_len_mm=5.0,
        width_mm=0.2,
        extra_vias=[blocking_gnd, backup_gnd_1, backup_gnd_2],
    )
    # Restrict GND pour tightly around backup vias so no new >=0.8mm via spot exists on GND pour.
    board.polygons.append(
        CopperPolygon("GND", "TopLayer", ((4.1, 7.4), (4.9, 7.4), (4.9, 8.2), (4.1, 8.2)))
    )

    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), target_skew_ps=0.0),
    )
    assert plan.status == "planned"
    via_patches = [p for p in plan.patches if p.kind == PatchKind.MOVE_STITCHING_VIA]
    assert len(via_patches) == 1
    vp = via_patches[0]
    assert vp.params["action"] == "delete"
    assert vp.params["to_mm"] is None
    assert vp.to_compact_dict()["params"]["to_mm"] is None  # lossless None preserved!

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    assert len(patched.vias) == 2


def test_multi_pair_meanders_stagger_at_distinct_nodes() -> None:
    """Different USB differential pairs must place meanders at staggered physical nodes."""
    stackup = _make_diff_board().stackup
    traces = [
        # Pair 1: USB1_P (22mm) / USB1_N (24mm)
        TraceSegment("USB1_P", "TopLayer", (5.0, 10.0), (27.0, 10.0), 0.2),
        TraceSegment("USB1_N", "TopLayer", (5.0, 10.4), (29.0, 10.4), 0.2),
        # Pair 2 running nearby: USB2_P (22mm) / USB2_N (24mm)
        TraceSegment("USB2_P", "TopLayer", (5.0, 12.2), (27.0, 12.2), 0.2),
        TraceSegment("USB2_N", "TopLayer", (5.0, 12.6), (29.0, 12.6), 0.2),
    ]
    board = BoardGeometry(
        name="multi_pair_stagger",
        stackup=stackup,
        nets={
            "USB1_P": NetInfo("USB1_P", is_high_speed=True),
            "USB1_N": NetInfo("USB1_N", is_high_speed=True),
            "USB2_P": NetInfo("USB2_P", is_high_speed=True),
            "USB2_N": NetInfo("USB2_N", is_high_speed=True),
        },
        traces=traces,
        outline=BoardOutline(((0.0, 0.0), (35.0, 0.0), (35.0, 22.0), (0.0, 22.0))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15, hole_clearance_mm=0.2, min_trace_width_mm=0.12
        ),
    )

    configs = [
        MeanderConfig(nets=("USB1_P", "USB1_N"), target_skew_ps=0.0),
        MeanderConfig(nets=("USB2_P", "USB2_N"), target_skew_ps=0.0),
    ]
    plans = plan_multi_pair_meanders(board, configs, stagger_distance_mm=5.5)
    assert len(plans) == 2
    assert all(p.status == "planned" and len(p.edits) == 1 for p in plans)

    c1 = plans[0].edits[0].meander_center_mm
    c2 = plans[1].edits[0].meander_center_mm
    assert "meander_center_mm" in plans[0].edits[0].to_compact_dict()
    assert math.dist(c1, c2) >= 5.5 - 1e-6

    patched, summary = apply_patches_to_geometry(board, [*plans[0].patches, *plans[1].patches])
    assert summary.skipped_patches == ()
    assert abs(_net_total_length(patched, "USB1_P") - _net_total_length(patched, "USB1_N")) < 0.03
    assert abs(_net_total_length(patched, "USB2_P") - _net_total_length(patched, "USB2_N")) < 0.03


def test_end_to_end_skew_and_meandering_across_unbridged_flow_through_esd() -> None:
    """Unbridged flow-through ESD (`D2` USBLC6-2) sums both branches end-to-end!"""
    stackup = _make_diff_board().stackup
    d2_comp = Component(
        refdes="D2",
        component_id="comp_d2",
        layer="TopLayer",
        x_mm=12.75,
        y_mm=10.2,
        value="USBLC6-2SC6",
        footprint="SOT-23-6",
    )
    pads = [
        # Connector J1
        Pad("J1", "3", "USB1_P", "TopLayer", 4.0, 10.0, 0.4, 0.25),
        Pad("J1", "2", "USB1_N", "TopLayer", 4.0, 10.4, 0.4, 0.25),
        # Flow-through ESD D2 (Pin 6 -> Pin 1 for USB1_P; Pin 4 -> Pin 3 for USB1_N; unbridged!)
        Pad("D2", "6", "USB1_P", "TopLayer", 12.0, 10.0, 0.4, 0.25),
        Pad("D2", "1", "USB1_P", "TopLayer", 13.5, 10.0, 0.4, 0.25),
        Pad("D2", "4", "USB1_N", "TopLayer", 12.0, 10.4, 0.4, 0.25),
        Pad("D2", "3", "USB1_N", "TopLayer", 13.5, 10.4, 0.4, 0.25),
        Pad("D2", "2", "GND", "TopLayer", 12.75, 9.1, 0.4, 0.25),
        Pad("D2", "5", "VBUS", "TopLayer", 12.75, 11.3, 0.4, 0.25),
        # MCU U1
        Pad("U1", "10", "USB1_P", "TopLayer", 28.5, 10.0, 0.4, 0.25),
        Pad("U1", "11", "USB1_N", "TopLayer", 30.7, 10.4, 0.4, 0.25),
    ]
    # Branch A (J1 -> D2) is IDENTICAL 8.0 mm on both nets!
    # Branch B (D2 -> U1) is 15.0 mm on USB1_P vs 17.2 mm on USB1_N -> end-to-end delta is 2.2 mm!
    traces = [
        TraceSegment("USB1_P", "TopLayer", (4.0, 10.0), (12.0, 10.0), 0.2),
        TraceSegment("USB1_P", "TopLayer", (13.5, 10.0), (28.5, 10.0), 0.2),
        TraceSegment("USB1_N", "TopLayer", (4.0, 10.4), (12.0, 10.4), 0.2),
        TraceSegment("USB1_N", "TopLayer", (13.5, 10.4), (30.7, 10.4), 0.2),
    ]
    board = BoardGeometry(
        name="esd_flow_through_board",
        stackup=stackup,
        nets={
            "USB1_P": NetInfo("USB1_P", is_high_speed=True),
            "USB1_N": NetInfo("USB1_N", is_high_speed=True),
            "GND": NetInfo("GND", is_ground=True),
            "VBUS": NetInfo("VBUS", is_power=True),
        },
        components=[d2_comp],
        pads=pads,
        traces=traces,
        outline=BoardOutline(((0.0, 0.0), (36.0, 0.0), (36.0, 20.0), (0.0, 20.0))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15, hole_clearance_mm=0.2, min_trace_width_mm=0.12
        ),
    )

    plan = plan_meander(
        board,
        MeanderConfig(nets=("USB1_P", "USB1_N"), target_skew_ps=0.0),
    )
    assert plan.status == "planned"
    assert plan.before_delta_mm == pytest.approx(2.2, abs=0.02)
    assert abs(plan.achieved_delta_mm - 2.2) < 0.02
    assert plan.after_delta_mm < 0.02
    assert len(plan.edits) == 1
    assert len(plan.esd_pin_pairs) == 2

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    # End-to-end sum of both branches on USB1_P now matches USB1_N (25.2 mm), D2 remains unbridged!
    assert abs(_net_total_length(patched, "USB1_P") - _net_total_length(patched, "USB1_N")) < 0.03
    for tr in patched.traces:
        if tr.net == "USB1_P":
            # No trace crosses x = 12.75 inside D2 between pin 6 (12.0) and pin 1 (13.5)!
            assert (
                max(tr.start_mm[0], tr.end_mm[0]) <= 12.05
                or min(tr.start_mm[0], tr.end_mm[0]) >= 13.45
            )


def test_return_ground_foreign_pad_buffer_and_zero_90deg_corners() -> None:
    """Meander excursions keep >= max(2*W, 0.45 mm) from foreign pads and have 0 90-deg corners."""
    # Foreign resistor pad R5.1 sits at (15.0, 9.2), only 0.45mm center-to-center from y=9.65;
    # meander must keep >= 0.45mm edge-to-pad clearance so coplanar return ground isn't pinched.
    r5_pad = Pad("R5", "1", "OTHER", "TopLayer", 15.0, 9.3, 0.5, 0.5)
    board = _make_diff_board(pos_len_mm=22.0, neg_len_mm=24.0, width_mm=0.2, extra_pads=[r5_pad])

    for style in ("arc", "45deg"):
        plan = plan_meander(
            board,
            MeanderConfig(nets=("USB_DP", "USB_DM"), style=style, target_skew_ps=0.0),
        )
        assert plan.status == "planned"
        edit = plan.patches[0].params["meander_edits"][0]
        # Verify zero 90-degree corners anywhere in the ordered primitive chain!
        chain = _ordered_chain_tangents(edit)
        for (_, _, _, t_out), (_, _, t_in, _) in zip(chain, chain[1:], strict=False):
            dot = t_out[0] * t_in[0] + t_out[1] * t_in[1]
            # Deflection angle <= 45.5 deg (cos(45.5) = 0.7009); a 90-deg corner has dot == 0.0!
            assert dot >= math.cos(math.radians(45.5)), f"Corner too sharp in {style}: dot={dot}"

        patched, _ = apply_patches_to_geometry(board, plan.patches)
        r5_geom = pad_shape(r5_pad)
        excursions = [
            tr
            for tr in patched.traces
            if tr.net == "USB_DP"
            and (abs(tr.start_mm[1] - 10.0) > 1e-5 or abs(tr.end_mm[1] - 10.0) > 1e-5)
        ]
        assert excursions
        for tr in excursions:
            gap = LineString((tr.start_mm, tr.end_mm)).distance(r5_geom) - 0.5 * tr.width_mm
            assert gap >= max(2.0 * 0.2, 0.45) - 1e-3


def test_plan_esd_and_crystal_fixes_virtual_apply_and_idempotency() -> None:
    """`plan_esd_and_crystal_fixes` adds crystal keepouts, removes vias, and splits ESD bypasses."""
    two_layer_stackup = [
        StackupLayer("TopLayer", 0, "copper", 0.035e-3),
        StackupLayer("Core", 1, "dielectric", 1.5e-3, "FR4", permittivity=4.4),
        StackupLayer("BottomLayer", 2, "copper", 0.035e-3),
    ]
    y1 = Component("Y1", "c_y1", "TopLayer", 10.0, 10.0, value="12MHz", footprint="SMD-3225")
    d1 = Component("D1", "c_d1", "TopLayer", 20.0, 10.0, value="USBLC6-2SC6", footprint="SOT-23-6")
    pads = [
        Pad("Y1", "1", "XTAL_IN", "TopLayer", 8.8, 10.0, 0.8, 1.2),
        Pad("Y1", "2", "XTAL_OUT", "TopLayer", 11.2, 10.0, 0.8, 1.2),
        Pad("D1", "6", "USB_DP", "TopLayer", 19.2, 10.0, 0.4, 0.25),
        Pad("D1", "1", "USB_DP", "TopLayer", 20.8, 10.0, 0.4, 0.25),
        Pad("D1", "2", "GND", "TopLayer", 20.0, 9.0, 0.4, 0.25),
    ]
    # Illegal internal via directly under crystal Y1 + full-board top/bottom GND pours covering Y1!
    internal_xtal_via = Via("GND", 10.0, 10.0, 0.3, 0.6, "TopLayer", "BottomLayer")
    outside_gnd_via = Via("GND", 3.0, 3.0, 0.3, 0.6, "TopLayer", "BottomLayer")
    full_pour = ((0.0, 0.0), (30.0, 0.0), (30.0, 20.0), (0.0, 20.0))

    # Illegal ESD bypass segment `(19.2, 10.0) -> (20.8, 10.0)` bridging D1.6 and D1.1!
    traces = [
        TraceSegment("USB_DP", "TopLayer", (14.0, 10.0), (19.2, 10.0), 0.2),  # Connector -> D1.6
        TraceSegment("USB_DP", "TopLayer", (19.2, 10.0), (20.8, 10.0), 0.2),  # ILLEGAL ESD BYPASS!
        TraceSegment("USB_DP", "TopLayer", (20.8, 10.0), (28.0, 10.0), 0.2),  # D1.1 -> MCU
    ]
    board = BoardGeometry(
        name="esd_xtal_fix_board",
        stackup=two_layer_stackup,
        nets={
            "USB_DP": NetInfo("USB_DP", is_high_speed=True),
            "XTAL_IN": NetInfo("XTAL_IN"),
            "XTAL_OUT": NetInfo("XTAL_OUT"),
            "GND": NetInfo("GND", is_ground=True),
        },
        components=[y1, d1],
        pads=pads,
        vias=[internal_xtal_via, outside_gnd_via],
        polygons=[
            CopperPolygon("GND", "TopLayer", full_pour),
            CopperPolygon("GND", "BottomLayer", full_pour),
        ],
        traces=traces,
    )

    fixes = plan_esd_and_crystal_fixes(board)
    kinds = {p.kind for p in fixes}
    assert kinds == {PatchKind.ADD_KEEPOUT_REGION, PatchKind.SPLIT_ESD_BYPASS}

    ko_patch = next(p for p in fixes if p.kind == PatchKind.ADD_KEEPOUT_REGION)
    esd_patch = next(p for p in fixes if p.kind == PatchKind.SPLIT_ESD_BYPASS)
    assert ko_patch.params["refdes"] == "Y1"
    assert ko_patch.params["layers"] == ["TopLayer", "BottomLayer"]
    assert ko_patch.params["remove_vias_mm"] == [[10.0, 10.0]]
    assert esd_patch.params["refdes"] == "D1"
    assert len(esd_patch.params["segments_mm"]) == 1

    patched, summary = apply_patches_to_geometry(board, fixes)
    assert summary.skipped_patches == ()
    assert len(summary.applied_patch_ids) == 2

    # 1. KeepoutRegion added on BOTH TopLayer and BottomLayer
    assert {k.layer for k in patched.keepouts} == {"TopLayer", "BottomLayer"}
    # 2. Internal crystal via at (10.0, 10.0) removed; outside via at (3.0, 3.0) preserved
    assert [(v.x_mm, v.y_mm) for v in patched.vias] == [(3.0, 3.0)]
    # 3. Crystal body cutout subtracted from BOTH TopLayer and BottomLayer copper polygons!
    for poly in patched.polygons:
        shapely_poly = Polygon(poly.exterior_mm, poly.holes_mm)
        assert not shapely_poly.covers(Point(10.0, 10.0))
        assert shapely_poly.covers(Point(3.0, 3.0))
    # 4. Illegal ESD bypass trace removed; incoming (14->19.2) and outgoing (20.8->28.0) remain!
    assert len(patched.traces) == 2
    assert {(t.start_mm, t.end_mm) for t in patched.traces} == {
        ((14.0, 10.0), (19.2, 10.0)),
        ((20.8, 10.0), (28.0, 10.0)),
    }

    # 5. Idempotency: running `plan_esd_and_crystal_fixes` again on `patched` produces zero patches!
    assert plan_esd_and_crystal_fixes(patched) == []


def test_plan_pad_teardrop_pour_and_virtual_apply() -> None:
    """`plan_pad_teardrop_pour` creates `ADD_TEARDROP_POUR` without bloating beyond SMD pad."""
    board = _make_diff_board()
    board.nets["VBUS"] = NetInfo("VBUS", is_power=True)
    smd_pad = Pad("C5", "1", "VBUS", "TopLayer", 18.0, 5.0, 0.5, 0.6)
    feed_via = Via(
        "VBUS", 16.8, 5.0, drill_mm=0.3, pad_mm=0.7, start_layer="TopLayer", end_layer="BottomLayer"
    )
    board.pads.append(smd_pad)
    board.vias.append(feed_via)

    patch = plan_pad_teardrop_pour(board, "VBUS", "TopLayer", (16.8, 5.0), smd_pad)
    assert patch is not None
    assert patch.kind == PatchKind.ADD_TEARDROP_POUR
    assert patch.params["pad_ref"] == "C5.1"
    assert patch.params["via_mm"] == [16.8, 5.0]
    assert len(patch.params["polygon_mm"]) >= 4
    assert len(patch.params["lines_mm"]) >= 2

    # Lossless compact serialization
    compact = patch.to_compact_dict()
    assert compact["kind"] == "add_teardrop_pour"
    assert compact["params"] == patch.params
    assert "dc_ir" in invalidated_models_for_patch(patch)

    # Every teardrop fan line width stays strictly <= min(pad.width_mm, pad.height_mm)!
    min_pad_dim = min(smd_pad.width_mm, smd_pad.height_mm)
    for ln in patch.params["lines_mm"]:
        assert ln[4] <= min_pad_dim + 1e-9

    patched, summary = apply_patches_to_geometry(board, [patch])
    assert summary.skipped_patches == ()
    assert summary.applied_patch_ids == (patch.patch_id,)
    vbus_polys = [p for p in patched.polygons if p.net == "VBUS" and p.layer == "TopLayer"]
    vbus_traces = [t for t in patched.traces if t.net == "VBUS" and t.layer == "TopLayer"]
    assert len(vbus_polys) == 1
    assert len(vbus_traces) == len(patch.params["lines_mm"])
    assert Polygon(vbus_polys[0].exterior_mm).area > 0.2


def _circumcircle_3pt(
    p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float]
) -> tuple[float, float, float]:
    """Return ``(cx, cy, radius)`` of the circle passing through three non-collinear points."""
    ax, ay = p0
    bx, by = p1
    cx, cy = p2
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    assert abs(d) > 1.0e-12, "Arc points are collinear"
    a2 = ax * ax + ay * ay
    b2 = bx * bx + by * by
    c2 = cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    return ux, uy, math.hypot(ax - ux, ay - uy)


def _signed_angle_delta(a_from: float, a_to: float) -> float:
    return (a_to - a_from + math.pi) % (2.0 * math.pi) - math.pi


@pytest.mark.parametrize("sweep_deg", [90.0, -90.0, 180.0, -180.0, 45.0, -45.0])
@pytest.mark.parametrize(
    ("start", "end"),
    [
        ((0.0, 0.0), (2.0, 0.0)),
        ((3.5, -1.2), (4.7, 0.8)),
        ((-2.0, 5.0), (-2.0, 2.6)),
    ],
)
def test_arc_midpoint_mm_cocircular_equal_radius_and_half_sweep(
    sweep_deg: float,
    start: tuple[float, float],
    end: tuple[float, float],
) -> None:
    mid_x, mid_y, radius_mm, arc_len_mm = arc_midpoint_mm(
        start[0], start[1], end[0], end[1], sweep_deg
    )
    mid = (mid_x, mid_y)

    # All 3 points lie on the exact same circle with radius == radius_mm.
    cx, cy, r_fit = _circumcircle_3pt(start, mid, end)
    assert r_fit == pytest.approx(radius_mm, abs=1e-12)
    assert math.dist(start, (cx, cy)) == pytest.approx(radius_mm, abs=1e-12)
    assert math.dist(mid, (cx, cy)) == pytest.approx(radius_mm, abs=1e-12)
    assert math.dist(end, (cx, cy)) == pytest.approx(radius_mm, abs=1e-12)

    # Midpoint sits at exact half-sweep along the directed arc start -> mid -> end.
    half_rad = 0.5 * math.radians(sweep_deg)
    a_start = math.atan2(start[1] - cy, start[0] - cx)
    a_mid = math.atan2(mid[1] - cy, mid[0] - cx)
    a_end = math.atan2(end[1] - cy, end[0] - cx)
    assert _signed_angle_delta(a_start, a_mid) == pytest.approx(half_rad, abs=1e-12)
    assert _signed_angle_delta(a_mid, a_end) == pytest.approx(half_rad, abs=1e-12)

    # Analytical arc length matches R * |sweep| and `_exact_arc_length`.
    expected_len = radius_mm * abs(math.radians(sweep_deg))
    assert arc_len_mm == pytest.approx(expected_len, abs=1e-12)
    assert arc_len_mm == pytest.approx(
        exact_arc_length(start[0], start[1], end[0], end[1], sweep_deg), abs=1e-12
    )

    # KiCad Y-down flip round-trip preserves exact 3-point arc geometry and length.
    _, rt_len = _arc_geometry(start, mid, end)
    assert rt_len == pytest.approx(arc_len_mm, abs=1e-9)


def test_path_length_mm_usage_and_require_arc_meander_self_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`meander_planner` uses `TraceSegment.path_length_mm` and forwards `require_arc_meander`."""
    # Pre-existing arc segment with chord=2.0 mm but true semicircle arc length=pi mm.
    arc_seg = TraceSegment(
        "USB_DP",
        "TopLayer",
        (0.0, 10.0),
        (2.0, 10.0),
        0.2,
        editable=False,
        is_arc=True,
        arc_id=1,
        arc_mid_mm=(1.0, 11.0),
        arc_length_mm=math.pi,
    )
    board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2, extra_traces=[arc_seg])
    assert net_length_mm(board, "USB_DP") == pytest.approx(20.0 + math.pi, abs=1e-9)

    # Verify `_run_rule_self_check` forwards `require_arc_meander=True` when checker supports it.
    seen_calls: list[dict] = []
    modern_mod = types.ModuleType("eprjphys.solvers.diff_geometry_rules")

    def _modern_checker(
        b: BoardGeometry, *, nets=None, require_arc_meander: bool = False
    ) -> types.SimpleNamespace:
        seen_calls.append({"nets": nets, "require_arc_meander": require_arc_meander})
        return types.SimpleNamespace(findings=())

    modern_mod.evaluate_diff_geometry_rules = _modern_checker  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "eprjphys.patching.meander_planner._load_diff_geometry_rules",
        lambda: modern_mod,
    )

    clean_board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2)
    arc_plan = plan_meander(
        clean_board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), style="arc", target_skew_ps=0.0),
    )
    assert arc_plan.status == "planned"
    assert arc_plan.rule_check_passed is True
    assert len(seen_calls) == 2
    assert all(call["require_arc_meander"] is True for call in seen_calls)

    # For style="45deg", `require_arc_meander` is NOT forced True.
    seen_calls.clear()
    miter_plan = plan_meander(
        clean_board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), style="45deg", target_skew_ps=0.0),
    )
    assert miter_plan.status == "planned"
    assert len(seen_calls) == 2
    assert all(call["require_arc_meander"] is False for call in seen_calls)

    # Legacy checker without `require_arc_meander` parameter still executes smoothly.
    legacy_calls: list[dict] = []
    legacy_mod = types.ModuleType("eprjphys.solvers.diff_geometry_rules")

    def _legacy_checker(b: BoardGeometry, *, nets=None) -> types.SimpleNamespace:
        legacy_calls.append({"nets": nets})
        return types.SimpleNamespace(findings=())

    legacy_mod.evaluate_diff_geometry_rules = _legacy_checker  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "eprjphys.patching.meander_planner._load_diff_geometry_rules",
        lambda: legacy_mod,
    )
    legacy_plan = plan_meander(
        clean_board,
        MeanderConfig(nets=("USB_DP", "USB_DM"), style="arc", target_skew_ps=0.0),
    )
    assert legacy_plan.status == "planned"
    assert legacy_plan.rule_check_passed is True
    assert len(legacy_calls) == 2


def _make_synthetic_kicad_4layer_diff_project(
    tmp_path: Path,
    *,
    min_clearance_mm: float = 0.10,
    min_track_width_mm: float = 0.10,
    h_diel_mm: float = 0.10,
) -> tuple[Path, str]:
    """Create a 4-layer synthetic KiCad 10 `.kicad_pcb` + `.kicad_pro` with 0.12/0.12 diff pair.

    Geometry (KiCad Y-down mm):
    - Top horizontal coupled trunk (20.0 mm):
      LANE_P: (5.0, 10.00) -> (25.0, 10.00)
      LANE_N: (5.0, 10.24) -> (25.0, 10.24)
    - Concentric 180-deg circular arc U-turn around (25.0, 12.24):
      LANE_N (inner, R=2.00 mm): (25.0, 10.24) -> mid (27.00, 12.24) -> (25.0, 14.24)
      LANE_P (outer, R=2.24 mm): (25.0, 10.00) -> mid (27.24, 12.24) -> (25.0, 14.48)
    - Bottom horizontal coupled trunk (10.0 mm) to receiver U2:
      LANE_N: (25.0, 14.24) -> (15.0, 14.24)
      LANE_P: (25.0, 14.48) -> (15.0, 14.48)
    Exact initial skew = (2.24 - 2.00) * pi = 0.753982 mm (LANE_N shorter).
    """
    target_segment_line = (
        '      (segment (start 5.0 10.24) (end 25.0 10.24) '
        '(width 0.12) (layer "F.Cu") (net "LANE_N"))'
    )
    pcb_text = f"""(kicad_pcb (version 20260101) (generator "pcbnew") (generator_version "10.0")
      (general (thickness 1.6))
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" power)
        (2 "In2.Cu" power)
        (31 "B.Cu" signal)
        (44 "Edge.Cuts" user)
      )
      (setup
        (stackup
          (layer "F.Cu" (type "copper") (thickness 0.035))
          (layer "dielectric 1" (type "prepreg") (thickness {h_diel_mm:.4f})
            (material "FR4") (epsilon_r 4.2))
          (layer "In1.Cu" (type "copper") (thickness 0.0175))
          (layer "dielectric 2" (type "core") (thickness 1.265) (material "FR4") (epsilon_r 4.4))
          (layer "In2.Cu" (type "copper") (thickness 0.0175))
          (layer "dielectric 3" (type "prepreg") (thickness {h_diel_mm:.4f})
            (material "FR4") (epsilon_r 4.2))
          (layer "B.Cu" (type "copper") (thickness 0.035))
        )
      )
      (net 0 "")
      (net 1 "LANE_P")
      (net 2 "LANE_N")
      (net 3 "GND")
      (net 4 "VCC")
      (footprint "Pkg:TX_DRV" (layer "F.Cu") (at 5.0 10.12)
        (property "Reference" "U1")
        (property "Value" "SYNTH_TX")
        (pad "1" smd rect (at 0 -0.12) (size 0.18 0.12) (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 0.12) (size 0.18 0.12) (layers "F.Cu") (net 2 "LANE_N"))
      )
      (footprint "Pkg:RX_RCV" (layer "F.Cu") (at 15.0 14.36)
        (property "Reference" "U2")
        (property "Value" "SYNTH_RX")
        (pad "1" smd rect (at 0 0.12) (size 0.18 0.12) (layers "F.Cu") (net 1 "LANE_P"))
        (pad "2" smd rect (at 0 -0.12) (size 0.18 0.12) (layers "F.Cu") (net 2 "LANE_N"))
      )
      (segment (start 5.0 10.0) (end 25.0 10.0) (width 0.12) (layer "F.Cu") (net "LANE_P"))
      (arc (start 25.0 10.0) (mid 27.24 12.24) (end 25.0 14.48)
        (width 0.12) (layer "F.Cu") (net "LANE_P"))
      (segment (start 25.0 14.48) (end 15.0 14.48) (width 0.12) (layer "F.Cu") (net "LANE_P"))
{target_segment_line}
      (arc (start 25.0 10.24) (mid 27.0 12.24) (end 25.0 14.24)
        (width 0.12) (layer "F.Cu") (net "LANE_N"))
      (segment (start 25.0 14.24) (end 15.0 14.24) (width 0.12) (layer "F.Cu") (net "LANE_N"))
      (zone (net 3) (net_name "GND") (layer "In1.Cu") (name "GND_PLANE")
        (polygon (pts (xy 0 0) (xy 35 0) (xy 35 25) (xy 0 25)))
        (filled_polygon (layer "In1.Cu")
          (pts (xy 0.5 0.5) (xy 34.5 0.5) (xy 34.5 24.5) (xy 0.5 24.5)))
      )
      (zone (net 4) (net_name "VCC") (layer "In2.Cu") (name "VCC_PLANE")
        (polygon (pts (xy 0 0) (xy 35 0) (xy 35 25) (xy 0 25)))
        (filled_polygon (layer "In2.Cu")
          (pts (xy 0.5 0.5) (xy 34.5 0.5) (xy 34.5 24.5) (xy 0.5 24.5)))
      )
      (gr_rect (start 0 0) (end 35 25) (layer "Edge.Cuts") (width 0.1))
    )
    """
    pcb_path = tmp_path / "synth_diff_4l.kicad_pcb"
    pro_path = tmp_path / "synth_diff_4l.kicad_pro"
    pcb_path.write_text(pcb_text, encoding="utf-8")
    pro_path.write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": {
                            "min_track_width": min_track_width_mm,
                            "min_clearance": min_clearance_mm,
                            "min_via_diameter": 0.40,
                            "min_through_hole_diameter": 0.20,
                            "min_copper_edge_clearance": 0.30,
                        }
                    }
                },
                "net_settings": {
                    "classes": [
                        {
                            "name": "Default",
                            "clearance": 0.12,
                            "track_width": 0.12,
                            "via_diameter": 0.45,
                            "via_drill": 0.20,
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    return pcb_path, target_segment_line


def _kicad_arc_3pt_length(arc_dict: dict) -> float:
    """Compute exact 3-point arc length directly from a KiCad Y-down `arcs[]` entry."""
    s = (float(arc_dict["start_mm"][0]), float(arc_dict["start_mm"][1]))
    m = (float(arc_dict["mid_mm"][0]), float(arc_dict["mid_mm"][1]))
    e = (float(arc_dict["end_mm"][0]), float(arc_dict["end_mm"][1]))
    cx, cy, radius = _circumcircle_3pt(s, m, e)
    assert math.dist(s, (cx, cy)) == pytest.approx(radius, abs=1e-9)
    assert math.dist(m, (cx, cy)) == pytest.approx(radius, abs=1e-9)
    assert math.dist(e, (cx, cy)) == pytest.approx(radius, abs=1e-9)
    a_s = math.atan2(s[1] - cy, s[0] - cx)
    a_m = math.atan2(m[1] - cy, m[0] - cx)
    a_e = math.atan2(e[1] - cy, e[0] - cx)
    two_pi = 2.0 * math.pi
    d_m = (a_m - a_s) % two_pi
    d_e = (a_e - a_s) % two_pi
    sweep = d_e if d_m <= d_e else d_e - two_pi
    assert abs(_signed_angle_delta(a_s, a_m) - 0.5 * sweep) < 1e-9
    return radius * abs(sweep)


@pytest.mark.parametrize("min_clearance_mm", [0.10, 0.12])
def test_kicad_offline_cli_arc_meander_closed_loop(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    min_clearance_mm: float,
) -> None:
    """Offline KiCad CLI `plan-length-match` -> `kicad_primitives` -> writeback -> reload."""
    pcb_path, target_segment_line = _make_synthetic_kicad_4layer_diff_project(
        tmp_path,
        min_clearance_mm=min_clearance_mm,
        min_track_width_mm=0.10,
    )

    # 1. Verify direct offline `plan_meander` works on the KiCad 4-layer 0.12/0.12 board.
    board = load_kicad_board(pcb_path)
    assert board.source_eda == "kicad"
    assert board.design_rules is not None
    assert board.design_rules.min_clearance_mm == pytest.approx(min_clearance_mm)

    direct_plan = plan_meander(
        board,
        MeanderConfig(
            pair="LANE_P/LANE_N",
            style="arc",
            spacing_ratio=3.5,
            target_skew_ps=0.0,
        ),
    )
    assert direct_plan.status == "planned"
    assert direct_plan.rule_check_passed is True
    expected_skew_mm = 0.24 * math.pi
    assert direct_plan.before_delta_mm == pytest.approx(expected_skew_mm, abs=0.02)
    assert direct_plan.after_delta_mm < 0.02

    # 2. Verify offline CLI `eprjphys patch plan-length-match --board-path ...` end-to-end.
    exit_code = cli_main(
        [
            "patch",
            "plan-length-match",
            "--board-path",
            str(pcb_path),
            "--pair",
            "LANE_P/LANE_N",
            "--style",
            "arc",
            "--spacing-ratio",
            "3.5",
        ]
    )
    assert exit_code == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["ok"] is True
    assert cli_payload["status"] == "planned"
    assert cli_payload["style"] == "arc"
    assert cli_payload["rule_check_passed"] is True
    assert cli_payload["after_delta_mm"] < 0.02

    # Neither `edits[]` nor `patches[].params.meander_edits[]` drops 3-point arcs or KiCad output.
    assert len(cli_payload["edits"]) == 1
    edit_summary = cli_payload["edits"][0]
    patch_edit = cli_payload["patches"][0]["params"]["meander_edits"][0]
    for container in (edit_summary, patch_edit):
        assert "arc_3pt_mm" in container and len(container["arc_3pt_mm"]) >= 4
        assert "kicad_primitives" in container

    kp = patch_edit["kicad_primitives"]
    assert edit_summary["kicad_primitives"] == kp
    assert kp["layer"] == "F.Cu"
    assert kp["net"] == "LANE_N"
    assert kp["width_mm"] == pytest.approx(0.12, abs=1e-9)

    # Verify KiCad Y-down coordinates (`y_kicad = -y_ir`).
    rep = kp["replace_segment"]
    assert rep["start_mm"] == pytest.approx([5.0, 10.24], abs=1e-9)
    assert rep["end_mm"] == pytest.approx([25.0, 10.24], abs=1e-9)
    assert rep["width_mm"] == pytest.approx(0.12, abs=1e-9)
    assert len(kp["segments"]) >= 2
    assert len(kp["arcs"]) == len(patch_edit["arc_3pt_mm"])
    for a_ir, a_kc in zip(patch_edit["arc_3pt_mm"], kp["arcs"], strict=True):
        assert a_kc["start_mm"][0] == pytest.approx(a_ir["start_mm"][0], abs=1e-12)
        assert a_kc["start_mm"][1] == pytest.approx(-a_ir["start_mm"][1], abs=1e-12)
        assert a_kc["mid_mm"][0] == pytest.approx(a_ir["mid_mm"][0], abs=1e-12)
        assert a_kc["mid_mm"][1] == pytest.approx(-a_ir["mid_mm"][1], abs=1e-12)
        assert a_kc["end_mm"][0] == pytest.approx(a_ir["end_mm"][0], abs=1e-12)
        assert a_kc["end_mm"][1] == pytest.approx(-a_ir["end_mm"][1], abs=1e-12)
        assert a_kc["width_mm"] == pytest.approx(0.12, abs=1e-9)

    # Verify 3-point arcs are cocircular with exact arc lengths matching `achieved_delta_mm`.
    orig_len = math.dist(rep["start_mm"], rep["end_mm"])
    seg_total = sum(math.dist(s["start_mm"], s["end_mm"]) for s in kp["segments"])
    arc_total = sum(_kicad_arc_3pt_length(a) for a in kp["arcs"])
    achieved_delta = float(cli_payload["achieved_delta_mm"])
    assert (seg_total + arc_total - orig_len) == pytest.approx(achieved_delta, abs=1e-4)

    # 3. Write `kicad_primitives` directly back into `.kicad_pcb` as real `(segment)` + `(arc)`!
    emitted_sexprs: list[str] = []
    for s in kp["segments"]:
        emitted_sexprs.append(
            f'      (segment (start {s["start_mm"][0]:.12f} {s["start_mm"][1]:.12f}) '
            f'(end {s["end_mm"][0]:.12f} {s["end_mm"][1]:.12f}) '
            f'(width {s["width_mm"]:.6f}) (layer "{kp["layer"]}") (net "{kp["net"]}"))'
        )
    for a in kp["arcs"]:
        emitted_sexprs.append(
            f'      (arc (start {a["start_mm"][0]:.12f} {a["start_mm"][1]:.12f}) '
            f'(mid {a["mid_mm"][0]:.12f} {a["mid_mm"][1]:.12f}) '
            f'(end {a["end_mm"][0]:.12f} {a["end_mm"][1]:.12f}) '
            f'(width {a["width_mm"]:.6f}) (layer "{kp["layer"]}") (net "{kp["net"]}"))'
        )

    orig_text = pcb_path.read_text(encoding="utf-8")
    assert target_segment_line in orig_text
    updated_pcb = tmp_path / "synth_diff_4l_meandered.kicad_pcb"
    updated_pro = tmp_path / "synth_diff_4l_meandered.kicad_pro"
    updated_pcb.write_text(
        orig_text.replace(target_segment_line, "\n".join(emitted_sexprs), 1),
        encoding="utf-8",
    )
    updated_pro.write_text(
        (tmp_path / "synth_diff_4l.kicad_pro").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    # 4. Reload updated `.kicad_pcb` and verify geometry, skew, arcs, and `route_quality`.
    reloaded = load_kicad_board(updated_pcb)
    lane_n_arcs = [t for t in reloaded.traces_on_net("LANE_N") if t.is_arc]
    # 1 pre-existing 180-deg turn arc + >=4 newly written meander arcs!
    assert len({t.arc_id for t in lane_n_arcs}) >= 1 + len(kp["arcs"])
    assert all(
        t.is_arc is True and t.editable is False and t.arc_mid_mm is not None for t in lane_n_arcs
    )

    rq = evaluate_route_quality(LayoutContext(reloaded), max_skew=0.05, gap=0.12)
    trunks = {row["net"]: row for row in rq["trunks"]}
    for net in ("LANE_P", "LANE_N"):
        assert trunks[net]["status"] == "pass"
        assert trunks[net]["dangling"] == []
        assert trunks[net]["issues"] == []
        assert trunks[net]["width_range_mm"] == [0.12, 0.12]

    (pair,) = rq["pairs"]
    assert set(pair["nets"]) == {"LANE_P", "LANE_N"}
    assert pair["skew_mm"] < 0.02
    assert pair["hard_issues"] == []
    for forbidden in ("skew", "width", "layers", "transitions", "via_imbalance"):
        assert forbidden not in pair["issues"]

    # Confirm diff_geometry_rules passes (forwarding `require_arc_meander=True` when available).
    dgr_kwargs: dict = {"nets": ["LANE_P", "LANE_N"], "meander_spacing_ratio": 3.5}
    if "require_arc_meander" in inspect.signature(evaluate_diff_geometry_rules).parameters:
        dgr_kwargs["require_arc_meander"] = True
    dgr_report = evaluate_diff_geometry_rules(reloaded, **dgr_kwargs)
    assert all(getattr(f, "severity", "").lower() != "error" for f in dgr_report.findings)
    assert all(f.rule_id != SI_MEANDER_GEOMETRY for f in dgr_report.findings)


@pytest.mark.parametrize("h_diel_mm", [0.10, 0.15])
def test_kicad_arc_length_match_closed_loop_layout_audit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    h_diel_mm: float,
) -> None:
    """Closed-loop: plan-length-match (style=arc, ratio=3.5) -> KiCad writeback -> layout_audit."""
    pcb_path, target_segment_line = _make_synthetic_kicad_4layer_diff_project(
        tmp_path,
        min_clearance_mm=0.10,
        min_track_width_mm=0.10,
        h_diel_mm=h_diel_mm,
    )
    expected_arm_gap = 3.5 * max(0.12, h_diel_mm)

    exit_code = cli_main(
        [
            "patch",
            "plan-length-match",
            "--board-path",
            str(pcb_path),
            "--pair",
            "LANE_P/LANE_N",
            "--style",
            "arc",
            "--spacing-ratio",
            "3.5",
        ]
    )
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["status"] == "planned"
    assert payload["rule_check_passed"] is True
    assert payload["after_delta_mm"] < 0.02
    assert payload["edits"][0]["spacing_mm"] == pytest.approx(expected_arm_gap, abs=1e-6)

    kp = payload["patches"][0]["params"]["meander_edits"][0]["kicad_primitives"]
    emitted_sexprs: list[str] = []
    for s in kp["segments"]:
        emitted_sexprs.append(
            f'      (segment (start {s["start_mm"][0]:.12f} {s["start_mm"][1]:.12f}) '
            f'(end {s["end_mm"][0]:.12f} {s["end_mm"][1]:.12f}) '
            f'(width {s["width_mm"]:.6f}) (layer "{kp["layer"]}") (net "{kp["net"]}"))'
        )
    for a in kp["arcs"]:
        emitted_sexprs.append(
            f'      (arc (start {a["start_mm"][0]:.12f} {a["start_mm"][1]:.12f}) '
            f'(mid {a["mid_mm"][0]:.12f} {a["mid_mm"][1]:.12f}) '
            f'(end {a["end_mm"][0]:.12f} {a["end_mm"][1]:.12f}) '
            f'(width {a["width_mm"]:.6f}) (layer "{kp["layer"]}") (net "{kp["net"]}"))'
        )

    updated_pcb = tmp_path / f"audit_hdiel_{h_diel_mm:.2f}.kicad_pcb"
    updated_pro = tmp_path / f"audit_hdiel_{h_diel_mm:.2f}.kicad_pro"
    updated_pcb.write_text(
        pcb_path.read_text(encoding="utf-8").replace(
            target_segment_line, "\n".join(emitted_sexprs), 1
        ),
        encoding="utf-8",
    )
    updated_pro.write_text(
        (tmp_path / "synth_diff_4l.kicad_pro").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    reloaded = load_kicad_board(updated_pcb)
    audit_report = layout_audit.audit(reloaded)
    dg = audit_report["diff_geometry"]
    assert dg["passed"] is True, f"Unexpected diff_geometry failure: {dg['findings']}"
    assert dg["blocking_count"] == 0
    assert dg["counts_by_rule"].get(SI_MEANDER_GEOMETRY, 0) == 0
    assert not any(f.get("rule_id") == SI_MEANDER_GEOMETRY for f in dg["findings"])
    assert not any(SI_MEANDER_GEOMETRY in str(key) for key in audit_report["findings"])


def test_rule_self_check_forwards_spacing_ratio_and_catches_tight_spacing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_run_rule_self_check` forwards `meander_spacing_ratio` and fails on tight spacing."""
    seen_calls: list[dict] = []
    spy_mod = types.ModuleType("eprjphys.solvers.diff_geometry_rules")

    def _spy_checker(
        b: BoardGeometry,
        *,
        nets=None,
        require_arc_meander: bool = False,
        meander_spacing_ratio: float | None = None,
    ) -> types.SimpleNamespace:
        seen_calls.append(
            {
                "nets": nets,
                "require_arc_meander": require_arc_meander,
                "meander_spacing_ratio": meander_spacing_ratio,
            }
        )
        return types.SimpleNamespace(findings=())

    spy_mod.evaluate_diff_geometry_rules = _spy_checker  # type: ignore[attr-defined]
    monkeypatch.setattr(
        "eprjphys.patching.meander_planner._load_diff_geometry_rules",
        lambda: spy_mod,
    )
    clean_board = _make_diff_board(pos_len_mm=20.0, neg_len_mm=22.0, width_mm=0.2)
    plan_spy = plan_meander(
        clean_board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            style="arc",
            spacing_ratio=3.5,
            target_skew_ps=0.0,
        ),
    )
    assert plan_spy.status == "planned"
    assert len(seen_calls) == 2
    assert all(call["meander_spacing_ratio"] == pytest.approx(3.5) for call in seen_calls)
    assert all(call["require_arc_meander"] is True for call in seen_calls)

    # Real checker must fail self-check when explicit spacing_mm violates spacing_ratio=3.5.
    monkeypatch.undo()
    pcb_path, _ = _make_synthetic_kicad_4layer_diff_project(tmp_path, h_diel_mm=0.10)
    board = load_kicad_board(pcb_path)
    tight_plan = plan_meander(
        board,
        MeanderConfig(
            pair="LANE_P/LANE_N",
            style="arc",
            spacing_ratio=3.5,
            spacing_mm=0.36,
            target_skew_ps=0.0,
        ),
    )
    assert tight_plan.status == "planned"
    assert tight_plan.rule_check_passed is False
    assert any(
        f.get("rule_id") == SI_MEANDER_GEOMETRY
        and f.get("details", {}).get("subrule") == "self_coupling_spacing"
        for f in tight_plan.rule_check_findings
    )
